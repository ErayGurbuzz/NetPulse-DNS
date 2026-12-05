"""Authoritative UDP A-record service for the isolated test domain."""
from dataclasses import replace
import logging
import os
import socketserver
from time import monotonic

from dnslib import A, CLASS, DNSRecord, DNSError, QTYPE, RCODE, RR

from .config import Settings, load_settings
from .policies import SelectionContext, create_routing_policy
from .prober import ProbeMonitor

logger = logging.getLogger("netpulse_dns")


class DNSResponder:
    """Translate DNS questions into A responses using the active policy."""

    def __init__(self, settings: Settings, policy=None, monitor: ProbeMonitor | None = None, *, clock=monotonic):
        self.settings = settings
        self.policy = policy if policy is not None else create_routing_policy(settings.policy, hysteresis_fraction=settings.p4.hysteresis_fraction)
        self.monitor = monitor
        self.clock = clock

    def respond(self, payload: bytes, client: str = "unknown") -> bytes | None:
        try:
            query = DNSRecord.parse(payload)
        except (DNSError, ValueError) as error:
            logger.warning("Invalid DNS packet from %s: %s", client, error)
            return None

        if query.header.qr:
            return None

        reply = query.reply(aa=1, ra=0)
        name = str(query.q.qname).rstrip(".").lower()
        if name != self.settings.name:
            reply.header.rcode = RCODE.NXDOMAIN
        elif query.q.qclass != CLASS.IN:
            reply.header.rcode = RCODE.REFUSED
        elif query.q.qtype == QTYPE.A:
            health = self.monitor.snapshot() if self.monitor is not None else {}
            decision = self.policy.select(SelectionContext(
                self.settings.backends, health, self.clock(), name, client
            ))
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
                        ttl=self.settings.ttl,
                        rdata=A(backend.address),
                    )
                )
                logger.info("query=%s type=A policy=%s backend=%s ip=%s client=%s", name, self.settings.policy, backend.id, backend.address, client)
        else:
            # Known name, no record of this type: NOERROR and an empty answer.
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
    if override:
        settings = replace(settings, policy=override.strip().lower())
    monitor = ProbeMonitor(settings)
    # Initial health state is determined before DNS accepts queries.
    monitor.run_once()
    monitor.start()
    responder = DNSResponder(settings, monitor=monitor)
    try:
        with _UDPServer((settings.bind, settings.port), _UDPHandler) as server:
            server.responder = responder
            logger.info("DNS listening on %s:%d/udp, name=%s TTL=%ds policy=%s", settings.bind, settings.port, settings.name, settings.ttl, settings.policy)
            server.serve_forever()
    finally:
        monitor.stop()


if __name__ == "__main__":
    main()
