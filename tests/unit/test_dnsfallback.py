"""Name lookups past an ISP's filter (watchtracker.dnsfallback). No network."""

import socket
import unittest
from unittest import mock

from watchtracker import dnsfallback as d


def answer(*ips):
    return lambda host, port, *a: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in
                                   ((host,) if host[0].isdigit() else ips)]


class DnsFallback(unittest.TestCase):
    def setUp(self):
        d._cache.clear()

    def look(self, system, public, host="hubcloud.example"):
        with mock.patch.object(d, "_system", system), mock.patch.object(d, "_ask", public) as ask:
            return [x[4][0] for x in d.getaddrinfo(host, 443)], ask

    def test_the_systems_answer_is_used_when_it_is_not_a_block(self):
        ips, ask = self.look(answer("93.184.216.34"), mock.Mock())
        self.assertEqual(ips, ["93.184.216.34"])
        ask.assert_not_called()

    def test_a_block_address_is_replaced(self):
        ips, _ = self.look(answer("13.127.247.216"), mock.Mock(return_value=["104.21.1.1"]))
        self.assertEqual(ips, ["104.21.1.1"])

    def test_the_block_address_of_an_ipv6_only_network_is_known_too(self):
        self.assertTrue(d.blocked("64:ff9b::d7f:f7d8"))
        self.assertTrue(d.blocked("::ffff:13.127.247.216"))
        self.assertFalse(d.blocked("64:ff9b::102:304"))

    def test_without_any_answer_the_first_error_is_raised(self):
        def fails(host, port, *a):
            raise socket.gaierror(socket.EAI_NONAME, "no")
        with self.assertRaises(socket.gaierror):
            self.look(fails, mock.Mock(side_effect=OSError))
        self.assertEqual(d._cache, {})                    # offline is not remembered

    def test_addresses_and_local_names_are_left_alone(self):
        for host in ("127.0.0.1", "localhost", "::1"):
            self.assertFalse(d._is_name(host))


if __name__ == "__main__":
    unittest.main()
