import unittest
from msh.production_proxy import render
from msh.production_routes import GET,POST


class ProxyTests(unittest.TestCase):
    def test_exact_route_boundary(self):
        text=render("https://api.example.test","https://admin.example.test","10.40.0.0/24")
        self.assertIn("remote_ip 10.40.0.0/24",text)
        self.assertIn("reverse_proxy 127.0.0.1:8770",text)
        self.assertIn("reverse_proxy 127.0.0.1:8780",text)
        self.assertNotIn("trusted_proxies",text);self.assertNotIn("/health",text)
        paths=[set(l.strip().split()[1:]) for l in text.splitlines() if l.strip().startswith("path ")]
        self.assertEqual(paths,[GET,POST])

    def test_invalid_vpn_or_origin_rejected(self):
        for vpn in ("0.0.0.0/0","10.0.0.0/8","192.168.1.1/24","8.8.8.0/24","::/0"):
            with self.subTest(vpn=vpn),self.assertRaises(ValueError):render("https://api.example.test","https://admin.example.test",vpn)
        with self.assertRaises(ValueError):render("http://api.example.test","https://admin.example.test","10.40.0.0/24")
        with self.assertRaises(ValueError):render("https://api.example.test","https://api.example.test","10.40.0.0/24")
