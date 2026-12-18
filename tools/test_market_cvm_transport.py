"""Offline tests. Run with PYTHONPATH=cloudflare/src:tools."""
import socket
import ssl
import sys
from pathlib import Path
import unittest
from unittest.mock import MagicMock, call, patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "cloudflare" / "src")]

import probe_bemobi_cvm_rad as cvm  # noqa: E402
import verify_after_oslo_close as market  # noqa: E402


class TransportTests(unittest.TestCase):
    @patch.object(cvm.time, "sleep")
    def test_dns_recovery(self, sleep):
        for url, data in ((cvm.PAGE, None), (cvm.LIST, b"{}")):
            with self.subTest(url=url):
                opener = MagicMock()
                reply = MagicMock()
                response = reply.__enter__.return_value
                response.geturl.return_value = url
                response.read.return_value = b"ok"
                opener.open.side_effect = [
                    URLError(socket.gaierror(socket.EAI_NONAME, "dns")),
                    URLError(socket.gaierror(socket.EAI_AGAIN, "dns")), reply,
                ]
                self.assertEqual(cvm.read(opener, url, data=data), b"ok")
                self.assertEqual(sleep.call_args_list, [call(2), call(5)])
                sleep.reset_mock()
                self.assertEqual(opener.open.call_args.args[0].data, data)

    @patch.object(cvm.time, "sleep")
    def test_bounded_attempts(self, sleep):
        dns = URLError(socket.gaierror(socket.EAI_NONAME, "dns"))
        for url, error, count in (
            (cvm.PAGE, dns, 3),
            (cvm.DOWNLOAD, dns, 1),
            (cvm.PAGE, URLError(ssl.SSLCertVerificationError()), 1),
            (cvm.PAGE, HTTPError(cvm.PAGE, 403, "Forbidden", {}, None), 1),
        ):
            opener = MagicMock()
            opener.open.side_effect = error
            with self.assertRaises(URLError):
                cvm.read(opener, url)
            self.assertEqual(opener.open.call_count, count)

    @patch.object(market, "urlopen")
    def test_market_denial_stays_visible(self, fetch):
        url = "https://otellotracker.com/api/market/bemobi-after-oslo"
        fetch.side_effect = HTTPError(url, 403, "Forbidden", {}, None)
        with self.assertRaises(HTTPError) as caught:
            market.fetch_json(url)
        fetch.assert_called_once()
        request = fetch.call_args.args[0]
        self.assertIn("OtelloTracker-OsloClose", request.get_header("User-agent"))
        self.assertFalse(market.http_failure_evidence(caught.exception)["public_data_verified"])
