"""Authoritative UDP A-record service for the isolated test domain."""
from contextlib import nullcontext
from dataclasses import asdict, replace
import logging
import os
import socketserver
from threading import Lock
from time import monotonic

from dnslib import A, CLASS, DNSHeader, DNSRecord, DNSError, EDNS0, NS, QTYPE, RCODE, RR, SOA

from .config import Settings, load_settings
from .events import EventRecorder, record_event
from .policies import SelectionContext, create_routing_policy
from .prober import ProbeMonitor
from .ttl import DecisionTTL, FixedTTL, RuleTTL

logger = logging.getLogger("netpulse_dns")


class DNSResponder:
    """Translate DNS questions into A responses using the active policy."""

    def __init__(self, settings: Settings, policy=None, monitor: ProbeMonitor | None = None, *, clock=monotonic, recorder=None):
        self.settings = settings
        self.routes = {route.name: route for route in settings.routes}
        self.policies = {
            route.name: create_routing_policy(
                route.policy, hysteresis_fraction=settings.p4.hysteresis_fraction, metric=route.metric or "tcp",
                settings=settings, fixed_ttl=route.ttl if route.ttl_strategy == "fixed" else None,
            )
            for route in settings.routes
        }
        if policy is not None:
            self.policies[settings.name] = policy
        self.ttl_strategies = {
            route.name: {"fixed": FixedTTL(route.ttl), "rule": RuleTTL(), "decision": DecisionTTL()}[route.ttl_strategy]
            for route in settings.routes
        }
        self.zone = settings.zone
        self.ns_name = "ns." + self.zone
        self.existing_names = {self.zone, self.ns_name, *self.routes}
        # Rotası olmayan ara adlar da bölgede bulunur ve NODATA yanıtı alabilir.
        for route_name in self.routes:
            parent = route_name.split(".", 1)[1]
            while parent != self.zone:
                self.existing_names.add(parent)
                parent = parent.split(".", 1)[1]
        self.monitor = monitor
        self.clock = clock
        self.recorder = recorder
        self._decision_locks = {name: Lock() for name in self.routes}
        self._last_answer = {}
        if monitor is not None:
            for policy_instance in self.policies.values():
                observe = getattr(policy_instance, "observe", None)
                if observe is not None:
                    monitor.subscribe(observe)

    def _soa(self):
        return RR(self.zone, QTYPE.SOA, rclass=CLASS.IN,
                  ttl=self.settings.negative_ttl,
                  rdata=SOA(self.ns_name, "hostmaster." + self.zone,
                            (1, 3600, 600, 86400, self.settings.negative_ttl)))

    def respond(self, payload: bytes, client: str = "unknown") -> bytes | None:
        try:
            query = DNSRecord.parse(payload)
        except (DNSError, ValueError) as error:
            logger.warning("Invalid DNS packet from %s: %s", client, error)
            return None

        if query.header.qr:
            return None

        reply = DNSRecord(DNSHeader(id=query.header.id, qr=1, aa=0, ra=0,
                                    rd=query.header.rd, opcode=query.header.opcode),
                          questions=list(query.questions))
        if query.header.opcode != 0:
            reply.header.rcode = RCODE.NOTIMP
            return reply.pack()
        if len(query.questions) != 1:
            reply.header.rcode = RCODE.FORMERR
            return reply.pack()
        opts = [rr for rr in query.ar if rr.rtype == QTYPE.OPT]
        if len(opts) > 1 or any(str(rr.rname) != "." for rr in opts):
            reply.header.rcode = RCODE.FORMERR
            return reply.pack()
        if opts:
            # Laboratuvar, EDNS0 isteğine seçenek içermeyen bir OPT kaydıyla yanıt verir.
            version = (opts[0].ttl >> 16) & 0xff
            reply.add_ar(EDNS0(udp_len=1232, version=0, ext_rcode=1 if version else 0))
            if version:
                # BADVERS (16) için genişletilmiş hata değeri OPT kaydına yazılır.
                return reply.pack()
        name = str(query.q.qname).rstrip(".").lower()
        if query.q.qclass != CLASS.IN or not (name == self.zone or name.endswith("." + self.zone)):
            reply.header.rcode = RCODE.REFUSED
            return reply.pack()
        reply.header.aa = 1
        if query.q.qtype in (QTYPE.AXFR, QTYPE.IXFR):
            reply.header.aa = 0
            reply.header.rcode = RCODE.REFUSED
        elif name not in self.existing_names:
            reply.header.rcode = RCODE.NXDOMAIN
            reply.add_auth(self._soa())
        elif name == self.zone and query.q.qtype == QTYPE.SOA:
            reply.add_answer(self._soa())
        elif name == self.zone and query.q.qtype == QTYPE.NS:
            reply.add_answer(RR(self.zone, QTYPE.NS, rclass=CLASS.IN,
                                ttl=self.settings.negative_ttl, rdata=NS(self.ns_name)))
            reply.add_ar(RR(self.ns_name, QTYPE.A, rclass=CLASS.IN,
                            ttl=self.settings.negative_ttl, rdata=A(self.settings.nameserver_address)))
        elif name == self.ns_name and query.q.qtype == QTYPE.A:
            reply.add_answer(RR(self.ns_name, QTYPE.A, rclass=CLASS.IN,
                                ttl=self.settings.negative_ttl, rdata=A(self.settings.nameserver_address)))
        elif name in self.routes and query.q.qtype == QTYPE.A:
            # Her adın politikası ve yanıt geçmişi kendi kilidiyle korunur.
            with self._decision_locks[name]:
                route = self.routes[name]
                view = (self.monitor.routing_view(include_history=route.ttl_strategy == "rule")
                        if self.monitor is not None else nullcontext(({}, ())))
                with view as (health, history):
                    ctx = SelectionContext(self.settings.backends, health, self.clock(), name, client, history)
                    decision = self.policies[name].select(ctx)
                    if decision.backend_id is not None:
                        decision = replace(decision, ttl=self.ttl_strategies[name].ttl_for(ctx, decision))
                if decision.backend_id is None:
                    reply.header.rcode = RCODE.SERVFAIL
                    logger.warning("query=%s type=A result=SERVFAIL reason=no_eligible_backend client=%s", name, client)
                else:
                    backend = next(b for b in self.settings.backends if b.id == decision.backend_id)
                    reply.add_answer(
                        RR(
                            rname=query.q.qname,
                            rtype=QTYPE.A,
                            rclass=CLASS.IN,
                            ttl=decision.ttl,
                            rdata=A(backend.address),
                        )
                    )
                    logger.info("query=%s type=A policy=%s backend=%s ip=%s client=%s", name, self.routes[name].policy, backend.id, backend.address, client)
                if self.recorder is not None:
                    previous = self._last_answer.get(name)
                    changed = name in self._last_answer and previous != decision.backend_id
                    self._last_answer[name] = decision.backend_id
                    fields = dict(
                        name=name, policy=self.routes[name].policy, client=client,
                        ttl_strategy=route.ttl_strategy,
                        metric=route.metric or ("ttfb" if route.policy in ("p5", "p6", "p6-v0") else "tcp"),
                        query_id=query.header.id, decision_at=ctx.now,
                        round_id=next((state.round_id for state in health.values()), None),
                        backend=decision.backend_id, previous_backend=previous,
                        ttl=decision.ttl, reason=decision.reason, meta=dict(decision.meta),
                        selection_changed=changed,
                        rcode=RCODE.get(reply.header.rcode),
                    )
                    record_event(self.recorder, "dns_decision", **fields,
                                 snapshots={key: asdict(value) for key, value in health.items()})
                    if changed:
                        record_event(self.recorder, "selection_change", **fields)
        else:
            # Bilinen adda istenen kayıt türü yoksa NOERROR ve negatif önbellek için SOA dön.
            reply.add_auth(self._soa())
            logger.info("query=%s type=%s unsupported", name, QTYPE.get(query.q.qtype, str(query.q.qtype)))
        return reply.pack()


class _UDPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        packet, udp_socket = self.request
        response = self.server.responder.respond(packet, client=self.client_address[0])
        if response is not None:
            udp_socket.sendto(response, self.client_address)


class _UDPServer(socketserver.ThreadingMixIn, socketserver.UDPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    path = os.environ.get("NETPULSE_CONFIG", "config/lab.yaml")
    settings = load_settings(path)
    override = os.environ.get("NETPULSE_POLICY")
    if override and (policy := override.strip().lower()) != settings.policy:
        settings = replace(settings, policy=policy,
                           ttl_strategy="decision" if policy in ("p6", "p6-v0") else "fixed", metric=None)
    event_path = os.environ.get("NETPULSE_EVENT_LOG")
    try:
        event_file = open(event_path, "a", encoding="utf-8", buffering=1) if event_path else nullcontext(None)
    except OSError:
        logger.exception("Olay dosyası açılamadı: %s", event_path)
        event_file = nullcontext(None)
    with event_file as stream:
        recorder = EventRecorder(stream, run_id=os.environ.get("NETPULSE_RUN_ID")) if stream else None
        _serve(settings, recorder)


def _serve(settings, recorder):
    monitor = ProbeMonitor(settings, recorder=recorder)
    # DNS sorgularını kabul etmeden önce ilk tam ölçüm turunu yayınla.
    monitor.run_once()
    monitor.start()
    responder = DNSResponder(settings, monitor=monitor, recorder=recorder)
    try:
        with _UDPServer((settings.bind, settings.port), _UDPHandler) as server:
            server.responder = responder
            logger.info("DNS listening on %s:%d/udp, name=%s TTL=%ds policy=%s", settings.bind, settings.port, settings.name, settings.ttl, settings.policy)
            server.serve_forever()
    finally:
        monitor.stop()


if __name__ == "__main__":
    main()
