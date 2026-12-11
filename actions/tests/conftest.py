from __future__ import annotations

import httpx
import pytest
from fake_unifi import FakeUniFi
from net_helpers import Changes, FakeCloudflare

from app.audit import AuditLog
from app.net.cloudflare import CloudflareClient
from app.net.service import NetService, NetSettings
from app.net.spec import Spec
from app.net.unifi import UniFiClient

BASE = "https://192.168.1.108/proxy/network/integration"


@pytest.fixture(scope="session")
def spec() -> Spec:
    return Spec.load()


@pytest.fixture
def fake() -> FakeUniFi:
    return FakeUniFi()


@pytest.fixture
def fake_cf() -> FakeCloudflare:
    return FakeCloudflare()


class Ntfy:
    def __init__(self):
        self.posts: list[httpx.Request] = []

    def transport(self):
        def handle(req: httpx.Request):
            self.posts.append(req)
            return httpx.Response(200, json={"id": "x"})

        return httpx.MockTransport(handle)


@pytest.fixture
def ntfy() -> Ntfy:
    return Ntfy()


@pytest.fixture
def audit() -> AuditLog:
    return AuditLog(":memory:")


@pytest.fixture
def make_net(fake, fake_cf, spec, ntfy, audit):
    def make(clock=None, **cfg) -> NetService:
        settings = NetSettings(**{"unifi_api_key": "test-key",
                                  "cloudflare_token": "cf-test-token",
                                  "ntfy_url": "http://ntfy.test", "ntfy_token": "tk_publish",
                                  **cfg})
        kw = {"clock": clock} if clock else {}
        return NetService(
            audit, settings,
            unifi=UniFiClient(BASE, "test-key", transport=fake.transport()),
            cloudflare=CloudflareClient("cf-test-token", transport=fake_cf.transport()),
            spec=spec, ntfy_transport=ntfy.transport(), **kw)

    return make


@pytest.fixture
def net(make_net) -> NetService:
    return make_net()


@pytest.fixture
def changes(net) -> Changes:
    return Changes(net)


@pytest.fixture
def make_changes(make_net):
    return lambda **cfg: Changes(make_net(**cfg))
