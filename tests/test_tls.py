"""HTTPS for the Stage: certificate making and the links the server hands out."""

from cryptography import x509
from fastapi.testclient import TestClient

from app import main, tls
from app.main import app


def _sans(path):
    cert = x509.load_pem_x509_certificates(path.read_bytes())[0]
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.DNSName)), {
        str(i) for i in san.get_values_for_type(x509.IPAddress)
    }


def test_server_cert_covers_addresses_and_is_kept(tmp_path):
    crt, key = tls.ensure_server_cert(["192.168.1.50"], tmp_path)
    dns, ips = _sans(crt)
    assert "localhost" in dns
    assert {"127.0.0.1", "192.168.1.50"} <= ips
    chain = x509.load_pem_x509_certificates(crt.read_bytes())
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.crt").read_bytes())
    assert chain[0].issuer == ca.subject and chain[1] == ca  # served with its CA
    chain[0].verify_directly_issued_by(ca)

    before = crt.read_bytes()
    tls.ensure_server_cert(["192.168.1.50"], tmp_path)
    assert crt.read_bytes() == before  # nothing new to cover: kept


def test_new_address_new_server_cert_same_ca(tmp_path):
    tls.ensure_server_cert(["192.168.1.50"], tmp_path)
    ca_before = (tmp_path / "ca.crt").read_bytes()
    crt, _ = tls.ensure_server_cert(["10.0.0.7"], tmp_path)
    assert "10.0.0.7" in _sans(crt)[1]
    # A Stage machine that trusted the CA keeps trusting the new certificate.
    assert (tmp_path / "ca.crt").read_bytes() == ca_before


def test_links_stay_http_when_stage_https_is_on(monkeypatch):
    monkeypatch.setenv("KARAOKE_SERVE_HOST", "192.168.1.50")
    monkeypatch.setenv("KARAOKE_PORT", "8000")
    monkeypatch.setenv("KARAOKE_HTTPS_PORT", "8443")
    monkeypatch.setattr(main, "_https_mode", "stage")
    # Even a page opened over the HTTPS port hands phones the plain HTTP address.
    client = TestClient(app, base_url="https://192.168.1.50:8443")
    info = client.get("/api/network-info").json()
    assert info["stage_url"] == "https://192.168.1.50:8443/stage"
    assert info["join_url"] == "http://192.168.1.50:8000/join"
    assert info["control_url"] == "http://192.168.1.50:8000/control"
    assert info["ca_url"] == "http://192.168.1.50:8000/ca.crt"


def test_links_unchanged_without_https(monkeypatch):
    monkeypatch.setenv("KARAOKE_SERVE_HOST", "192.168.1.50")
    monkeypatch.delenv("KARAOKE_HTTPS_PORT", raising=False)
    client = TestClient(app, base_url="http://192.168.1.50:8000")
    info = client.get("/api/network-info").json()
    assert info["stage_url"] == "http://192.168.1.50:8000/stage"
    assert info["join_url"] == "http://192.168.1.50:8000/join"
    assert info["ca_url"] is None
    assert client.get("/ca.crt").status_code == 404


def test_status_and_renew_keep_ca_unless_asked(tmp_path):
    tls.ensure_server_cert(["192.168.1.50"], tmp_path)
    st = tls.status(tmp_path)
    assert st["server"]["days_left"] > 700 and st["ca"]["days_left"] > 3000
    assert "192.168.1.50" in st["server"]["names"]
    ca_before = (tmp_path / "ca.crt").read_bytes()
    srv_before = (tmp_path / "server.crt").read_bytes()

    tls.renew(False, ["192.168.1.50"], tmp_path)
    assert (tmp_path / "server.crt").read_bytes() != srv_before
    assert (tmp_path / "ca.crt").read_bytes() == ca_before  # installed CA keeps working

    tls.renew(True, ["192.168.1.50"], tmp_path)
    assert (tmp_path / "ca.crt").read_bytes() != ca_before


def _https_env(monkeypatch, mode):
    from app import main

    monkeypatch.setenv("KARAOKE_SERVE_HOST", "192.168.1.50")
    monkeypatch.setenv("KARAOKE_PORT", "8000")
    monkeypatch.setenv("KARAOKE_HTTPS_PORT", "8443")
    monkeypatch.setattr(main, "_https_mode", mode)
    return TestClient(app, base_url="http://192.168.1.50:8000", follow_redirects=False)


def test_https_modes_links_and_redirects(monkeypatch):
    client = _https_env(monkeypatch, "host")
    info = client.get("/api/network-info").json()
    assert info["control_url"] == "https://192.168.1.50:8443/control"
    assert info["join_url"] == "http://192.168.1.50:8000/join"
    r = client.get("/control?x=1")
    assert r.status_code == 307 and r.headers["location"] == "https://192.168.1.50:8443/control?x=1"
    assert client.get("/join").status_code == 200

    client = _https_env(monkeypatch, "all")
    assert client.get("/api/network-info").json()["join_url"] == "https://192.168.1.50:8443/join"
    assert client.get("/join").status_code == 307
    assert client.get("/api/network-info").status_code == 200  # API never redirected

    client = _https_env(monkeypatch, "off")
    info = client.get("/api/network-info").json()
    assert info["stage_url"] == "http://192.168.1.50:8000/stage"
    assert client.get("/stage").status_code == 200


def test_localhost_never_redirected(monkeypatch):
    _https_env(monkeypatch, "all")
    client = TestClient(app, base_url="http://localhost:8000", follow_redirects=False)
    assert client.get("/stage").status_code == 200
