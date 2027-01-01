"""Independent wire compatibility tests; no dashboard imports."""
import secrets
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.protocol import encode, identity, message, verify


class ProtocolTests(unittest.TestCase):
    def test_documented_serialization_fixture(self):
        self.assertEqual(message({"protocol": 1, "name": "Fixture"}),
                         b'opencode-stats-agent-check-in-v1\n{"name":"Fixture","protocol":1}')

    def body(self, **extra):
        key = Ed25519PrivateKey.generate()
        public = encode(key.public_key().public_bytes_raw())
        body = {"protocol": 1, "public_key": public, "nonce": encode(secrets.token_bytes(32)),
                "name": "Synthetic", "platform": "linux", "version": "0.1.0", **extra}
        body["signature"] = encode(key.sign(message(body)))
        return body

    def test_enrollment_and_operation_clients_remain_compatible(self):
        for body in (self.body(), self.body(capabilities=["operations_v1"], results=[])):
            self.assertEqual(verify(body), identity(body["public_key"]))

    def test_results_are_signed_and_bounded(self):
        result = {"id": secrets.token_hex(16), "status": "succeeded", "result": {"configured": 1}}
        body = self.body(capabilities=["operations_v1"], results=[result])
        verify(body)
        body["results"][0]["result"]["configured"] = 2
        with self.assertRaises(ValueError):
            verify(body)
        for extra in ({"capabilities": ["shell"]}, {"results": [{"id": "bad"}]},
                      {"results": [result, result]}, {"protocol": True}):
            with self.assertRaises(ValueError):
                verify(self.body(**extra))


if __name__ == "__main__":
    unittest.main()
