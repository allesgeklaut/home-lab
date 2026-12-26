import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "config"))
from gpu_containers import PortainerContainers


class GatewayClientTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "LIFECYCLE_URL": "https://lifecycle-gateway:8443",
            "LIFECYCLE_API_KEY": "restricted-dummy",
            "LIFECYCLE_ENV_ID": "3",
            "LIFECYCLE_CA_FILE": "/fixture/gateway.pem",
        }

    def client(self):
        with patch.dict(os.environ, self.env, clear=True), \
                patch("gpu_containers.ssl.create_default_context") as context:
            client = PortainerContainers()
        context.assert_called_once_with(cafile="/fixture/gateway.pem")
        self.assertEqual(client._headers, {"X-API-Key": "restricted-dummy"})
        self.assertEqual(client.env_id, "3")
        return client

    def test_gateway_configuration_needs_no_admin_token(self):
        self.client()

    def test_insecure_or_ambiguous_origin_rejected(self):
        for url in ("http://gateway", "https://user:pass@gateway", "https://gateway/path", "https://gateway?x=1"):
            with patch.dict(os.environ, {**self.env, "LIFECYCLE_URL": url}, clear=True):
                with self.assertRaises(ValueError):
                    PortainerContainers()

    def test_missing_credentials_or_certificate_do_not_fallback(self):
        for missing in ("LIFECYCLE_API_KEY", "LIFECYCLE_ENV_ID", "LIFECYCLE_CA_FILE"):
            env = dict(self.env)
            del env[missing]
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(KeyError):
                    PortainerContainers()

    def test_missing_certificate_fails_closed(self):
        with patch.dict(os.environ, self.env, clear=True):
            with self.assertRaises(FileNotFoundError):
                PortainerContainers()

    def test_legacy_admin_configuration_is_not_supported(self):
        with patch.dict(os.environ, {"PORTAINER_URL": "https://portainer.invalid",
                                     "PORTAINER_API_KEY": "admin-fixture", "PORTAINER_ENV_ID": "3"}, clear=True):
            with self.assertRaises(ValueError):
                PortainerContainers()

    def test_empty_certificate_is_rejected_before_tls_setup(self):
        with patch.dict(os.environ, {**self.env, "LIFECYCLE_CA_FILE": ""}, clear=True), \
                patch("gpu_containers.ssl.create_default_context") as context:
            with self.assertRaises(ValueError):
                PortainerContainers()
        context.assert_not_called()

    def test_operations_use_gateway_and_disable_redirects(self):
        client = self.client()
        response = Mock(status=200, content_length=None)
        response.json = AsyncMock(return_value={"State": {"Running": True}})
        cm = AsyncMock()
        cm.__aenter__.return_value = response
        session = Mock()
        session.get.return_value = cm
        session.post.return_value = cm
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        with patch("gpu_containers.aiohttp.ClientSession", return_value=session_cm):
            self.assertTrue(asyncio.run(client.is_running("comfyui")))
            self.assertTrue(asyncio.run(client.start("comfyui")))
            self.assertTrue(asyncio.run(client.stop("comfyui")))
        calls = session.get.call_args_list + session.post.call_args_list
        for call in calls:
            self.assertTrue(call.args[0].startswith("https://lifecycle-gateway:8443/api/endpoints/3/"))
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["headers"], {"X-API-Key": "restricted-dummy"})

    def _is_running_with_response(self, status=200, payload=None, content_length=None):
        client = self.client()
        response = Mock(status=status, content_length=content_length)
        response.json = AsyncMock(return_value=payload)
        cm = AsyncMock()
        cm.__aenter__.return_value = response
        session = Mock()
        session.get.return_value = cm
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        with patch("gpu_containers.aiohttp.ClientSession", return_value=session_cm):
            return asyncio.run(client.is_running("comfyui"))

    def test_is_running_valid_boolean_proves_state(self):
        self.assertTrue(
            self._is_running_with_response(payload={"State": {"Running": True}})
        )
        self.assertFalse(
            self._is_running_with_response(payload={"State": {"Running": False}})
        )

    def test_is_running_malformed_or_partial_state_assumes_running(self):
        payloads = (
            {},
            {"State": None},
            {"State": []},
            {"State": "running"},
            {"State": {}},
            {"State": {"Running": None}},
            {"State": {"Running": 0}},
            {"State": {"Running": 1}},
            {"State": {"Running": "false"}},
            {"State": {"Running": []}},
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertTrue(self._is_running_with_response(payload=payload))

    def test_is_running_non_object_payload_assumes_running(self):
        for payload in (None, [], ["running"], "running", 1, True):
            with self.subTest(payload=payload):
                self.assertTrue(self._is_running_with_response(payload=payload))

    def test_give_up_reason_only_for_proof_or_refusal(self):
        client = self.client()

        def reason(status, payload=None):
            response = Mock(status=status, content_length=10)
            response.json = AsyncMock(return_value=payload)
            context = AsyncMock()
            context.__aenter__.return_value = response
            session = Mock()
            session.get.return_value = context
            session_context = AsyncMock()
            session_context.__aenter__.return_value = session
            with patch("gpu_containers.aiohttp.ClientSession", return_value=session_context):
                return asyncio.run(client.give_up_reason("radiance-nano"))

        self.assertIn("policy", reason(403))
        self.assertIn("exist", reason(404))
        self.assertIn("exited", reason(200, {"State": {"Running": False}}))
        for status, payload in ((200, {"State": {"Running": True}}), (200, {}), (200, []), (500, None), (502, None)):
            self.assertIsNone(reason(status, payload), (status, payload))

    def test_wait_health_gives_up_only_with_a_container_name(self):
        client = self.client()
        client.give_up_reason = AsyncMock(return_value="it has exited")
        session = Mock()
        session.get.side_effect = OSError("down")
        session_context = AsyncMock()
        session_context.__aenter__.return_value = session

        def wait(*args):
            clock = iter(range(0, 1000, 3))
            with patch("gpu_containers.aiohttp.ClientSession", return_value=session_context), \
                    patch("gpu_containers.time.time", lambda: next(clock)), \
                    patch("gpu_containers.asyncio.sleep", AsyncMock()):
                return asyncio.run(client.wait_health("http://down/health", 60, *args))

        self.assertFalse(wait())
        client.give_up_reason.assert_not_awaited()
        self.assertFalse(wait("radiance-nano"))
        client.give_up_reason.assert_awaited_once_with("radiance-nano")

    def test_is_running_404_still_proves_stopped(self):
        self.assertFalse(self._is_running_with_response(status=404))

    def test_is_running_non_200_still_assumes_running(self):
        for status in (204, 304, 401, 500, 503):
            with self.subTest(status=status):
                self.assertTrue(self._is_running_with_response(status=status))

    def test_outage_is_conservative_and_no_direct_fallback(self):
        client = self.client()
        with patch("gpu_containers.aiohttp.ClientSession", side_effect=OSError):
            self.assertTrue(asyncio.run(client.is_running("comfyui")))
            self.assertFalse(asyncio.run(client.start("comfyui")))
            self.assertFalse(asyncio.run(client.stop("comfyui")))


if __name__ == "__main__":
    unittest.main()
