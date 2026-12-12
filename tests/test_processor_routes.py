import io
import json
import time

import pytest
import yaml

from scripts import processor_routes as routes, relay_candidate as relay
from scripts.aws_batch import SITES, digest
from scripts.hosted_processor import PUBLIC, SITE
from vercel.api import site

JOB = dict(tree="a" * 40, baseline="cnb-data-old", rehearsal=False)
SHA = "b" * 64
ORIGIN = dict(period="20261216", producer="c" * 40, sha256="d" * 64)


def record(name):
    return {"name": name, "ticket": name * 3, "created": time.time(), "id": "run"}


def output(run, job=JOB):
    files = {name: name.encode() for name in PUBLIC}
    payload = {"items": [{}] * 50, "count": 50, "aws": ORIGIN}
    files["data/latest.json"] = json.dumps(payload).encode()
    manifest = {"processing": {**job, "ticket": run["ticket"], "input": SHA, "platform": run["name"]},
                "aws": ORIGIN, "latestSha256": digest(files["data/latest.json"]), "rowCount": 50,
                "assetHashes": {k: digest(v) for k, v in files.items() if k != "data/manifest.json"}}
    files["data/manifest.json"] = json.dumps(manifest).encode()
    return routes.archive(files)


def test_platform_contracts():
    gh = (routes.ROOT / ".github/workflows/process-aws.yml").read_text()
    gl = (routes.ROOT / ".gitlab-ci.yml").read_text()
    cnb = (routes.ROOT / ".cnb.yml").read_text()
    for name, job in zip(("github", "gitlab", "cnb"), (gh, gl, cnb)):
        assert yaml.safe_load(job)
        assert "python -m scripts.hosted_processor " + name in job
        assert "LAPTOP_TICKET" in job
        assert "scripts/crawl_" not in job
    assert 'CI_PIPELINE_SOURCE == "api"' in gl and "CI_COMMIT_REF_PROTECTED" in gl
    assert "actions/checkout@main" in gh and "actions/setup-python@main" in gh


def test_operator_can_remove_paid_provider(monkeypatch):
    monkeypatch.setenv("LAPTOP_PROCESSORS", "gitlab,github")
    assert routes.routes() == ("gitlab", "github")
    for invalid in ["", "unknown", "github,github"]:
        monkeypatch.setenv("LAPTOP_PROCESSORS", invalid)
        with pytest.raises(ValueError):
            routes.routes()


def test_outage_and_timeout_do_not_allow_late_winner(tmp_path, monkeypatch):
    attempts = []

    def prepare(name, *_):
        if name == "cnb":
            raise TimeoutError()
        return record(name)

    def dispatch(run, sha):
        attempts.append(run["name"])
        if run["name"] == "github":
            raise TimeoutError()
        return 4

    ledger = {}
    monkeypatch.setattr(routes, "prepare_route", prepare)
    monkeypatch.setattr(routes, "dispatch", dispatch)
    monkeypatch.setattr(routes, "status", lambda run: "pending" if run["name"] == "github" else "success")
    monkeypatch.setattr(routes, "candidate", lambda run, _: output(run))

    def tick():
        return routes.advance(tmp_path, ledger, lambda: None, JOB, SHA, ORIGIN, routes.DEFAULT)

    assert tick() is None and tick() is None and attempts == ["github"]
    ledger["attempts"][0]["created"] -= routes.WAIT + 1
    assert tick() is None and attempts == ["github", "gitlab"]
    files = tick()
    assert files.keys() == PUBLIC and ledger["winner"]["name"] == "gitlab"
    monkeypatch.setattr(routes, "status", lambda *_: pytest.fail("late completion must not replace winner"))
    assert tick() == files
    (tmp_path / SITE).write_bytes(b"changed")
    with pytest.raises(ValueError):
        tick()


def test_attestation_does_not_cross_inputs_or_platforms():
    run = record("github")
    data = output(run)
    for ref, job, sha, origin in [(record("gitlab"), JOB, SHA, ORIGIN),
                                  (dict(run, ticket="wrong"), JOB, SHA, ORIGIN),
                                  (run, dict(JOB, rehearsal=True), SHA, ORIGIN),
                                  (run, JOB, "changed", ORIGIN), (run, JOB, SHA, {})]:
        with pytest.raises(ValueError):
            routes.verify(data, ref, job, sha, origin)
    files = routes.verify(data, run, JOB, SHA, ORIGIN)
    for name in ("app.js", "data/latest.json", "../old"):
        with pytest.raises(ValueError):
            routes.verify(routes.archive({**files, name: b"{}"}), run, JOB, SHA, ORIGIN)


def test_gitlab_never_uploads_to_public_project(monkeypatch, tmp_path):
    monkeypatch.setattr(routes, "request", lambda *_: {"visibility": "public"})
    with pytest.raises(ValueError):
        routes.prepare_route("gitlab", tmp_path, JOB, SHA)


def test_rehearsal_cannot_publish(tmp_path):
    with pytest.raises(ValueError):
        relay.deliver(tmp_path, {"handoff": {}}, lambda: None, {}, dict(JOB, rehearsal=True))


def test_verified_fallback_when_github_unavailable(monkeypatch):
    run = record("gitlab")
    files = routes.verify(output(run), run, JOB, SHA, ORIGIN)
    monkeypatch.setattr(site, "expires", 0)
    monkeypatch.setattr(site, "cache", {})
    monkeypatch.setattr(site.urllib.request, "urlopen", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(site, "mirror_files", lambda: files)
    assert site.assets() == files
    monkeypatch.setattr(site, "expires", 0)
    monkeypatch.setattr(site, "mirror_files", lambda: dict(files, **{"app.js": b"stale"}))
    with pytest.raises(ValueError):
        site.assets()


def test_offline_cache_requires_digest(tmp_path):
    cache = tmp_path / "baseline"
    cache.mkdir()
    data = {"site": "sha256:" + digest(b"zip"), "manifest": "sha256:" + digest(b"meta"), "tag": "cnb-data-1"}
    (cache / "baseline.json").write_text(json.dumps(data))
    for value in (b"zip", b"meta"):
        (cache / digest(value)).write_bytes(value)
    assert routes.load_baseline(cache, offline=True)[0] == data["tag"]
    (cache / digest(b"zip")).write_bytes(b"wrong")
    with pytest.raises(ValueError):
        routes.load_baseline(cache, offline=True)


def test_refused_payment_switches_immediately(monkeypatch, tmp_path):
    attempts = []

    def dispatch(run, sha):
        attempts.append(run["name"])
        if run["name"] == "github":
            raise routes.Refused("HTTP 402")
        return "sn"

    monkeypatch.setattr(routes, "prepare_route", lambda name, *_: record(name))
    monkeypatch.setattr(routes, "dispatch", dispatch)
    ledger = {}
    assert routes.advance(tmp_path, ledger, lambda: None, JOB, SHA, ORIGIN, ("github", "cnb")) is None
    assert attempts == ["github", "cnb"]
    assert ledger["attempts"][0]["status"] == "refused"


def test_disconnected_release_keeps_verified_cf_only_until_recovery(monkeypatch, tmp_path):
    run = record("gitlab")
    data = output(run)
    (tmp_path / SITE).write_bytes(data)
    files = routes.verify(data, run, JOB, SHA, ORIGIN)
    state = {"handoff": {"winner": run, "output": digest(data)}, "commit": ORIGIN["producer"]}
    monkeypatch.setattr(relay, "github", lambda: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(relay, "matched", lambda *a: False)
    class Previous:
        status_code = 200
        content = b"prior"
    monkeypatch.setattr(relay.requests, "get", lambda *a, **k: Previous())
    pushes = []
    monkeypatch.setattr(relay, "cloudflare", lambda *args: pushes.append(args))
    with pytest.raises(ValueError, match="baseline"):
        relay.deliver(tmp_path, state, lambda: None, files, dict(JOB, base_sha="stale"))
    assert not pushes
    assert not relay.deliver(tmp_path, state, lambda: None, files, dict(JOB, base_sha=digest(b"prior")))
    assert len(pushes) == 1 and state["delivery"] == "release_pending"


def test_restart_after_release_does_not_upload_again(tmp_path):
    run = record("cnb")
    data = output(run)
    files = routes.verify(data, run, JOB, SHA, ORIGIN)
    (tmp_path / SITE).write_bytes(data)
    expected = "cnb-data-" + relay.tag(ORIGIN["period"], ORIGIN["sha256"])
    sizes = {"laptops-latest.json": files["data/latest.json"], "manifest.json": files["data/manifest.json"],
             SITE: data}
    assets = [{"name": n, "size": len(raw), "state": "uploaded", "digest": "sha256:" + digest(raw)}
              for n, raw in sizes.items()]
    class Api:
        def request(self, method, path):
            assert method == "GET" and path == "/releases/latest"
            return {"draft": False, "tag_name": expected, "assets": assets}
        def assets(self, release):
            return release["assets"]
    state = {"origin": ORIGIN}
    assert relay.release_once(Api(), tmp_path, state, lambda: None, files, JOB) == expected
    assets[0]["digest"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="bytes differ"):
        relay.release_once(Api(), tmp_path, state, lambda: None, files, JOB)


def test_mirror_http_identity_and_redirect_guard(monkeypatch):
    class Response(io.BytesIO):
        def geturl(self):
            return site.MIRROR

    def fetch(req, timeout):
        assert req.get_header("User-agent").startswith("crawl-laptops-site-mirror/")
        assert req.full_url.startswith(site.MIRROR)
        return Response(b"ok")

    monkeypatch.setattr(site.urllib.request, "urlopen", fetch)
    assert site.mirror_files() == {k: b"ok" for k in site.FILES}
    monkeypatch.setattr(Response, "geturl", lambda self: "https://unrelated.invalid")
    with pytest.raises(ValueError):
        site.mirror_files()
