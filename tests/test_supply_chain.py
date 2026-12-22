"""Supply chain: what the build and the cluster pull is pinned, and CI scans it."""

import re
from pathlib import Path

import pytest
import yaml

from chaos.executor import K6_IMAGE

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILES = sorted((ROOT / "services").glob("*/Dockerfile"))
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}\b")


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.parent.name)
def test_base_images_are_pinned_by_digest(dockerfile):
    froms = re.findall(r"^FROM\s+(\S+)", dockerfile.read_text(encoding="utf-8"), re.M)
    assert froms and all(DIGEST.search(f) for f in froms), froms


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.parent.name)
def test_the_dockerfile_frontend_is_pinned_and_on_the_first_line(dockerfile):
    first = dockerfile.read_text(encoding="utf-8").splitlines()[0]
    assert first.startswith("# syntax=docker/dockerfile:") and DIGEST.search(first), first


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: p.parent.name)
def test_downloads_in_dockerfiles_are_checksummed(dockerfile):
    for line in re.findall(r"^ADD\s+.*https?://.*$", dockerfile.read_text(encoding="utf-8"), re.M):
        assert re.search(r"--checksum=sha256:[0-9a-f]{64}\s", line), line


def test_third_party_images_in_the_chart_and_chaos_are_pinned_by_digest():
    values = yaml.safe_load((ROOT / "deploy" / "helm" / "opspilot" / "values.yaml").read_text(encoding="utf-8"))
    for image in (values["postgres"]["image"], values["trafficgen"]["image"], K6_IMAGE):
        assert DIGEST.search(image), image


WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit(workflow):
    wf = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    uses = [s["uses"] for job in wf["jobs"].values() for s in job.get("steps", []) if "uses" in s]
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses), uses


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_workflows_default_to_a_read_only_token(workflow):
    wf = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    assert wf["permissions"] == {"contents": "read"}


def test_ci_fails_on_known_vulnerabilities_before_images_are_pushed():
    security = CI["jobs"]["security"]
    runs = [s.get("run", "") for s in security["steps"]]
    assert any("pip-audit" in r for r in runs)
    assert any(" fs " in f" {r} " and "--exit-code 1" in r and "vuln" in r for r in runs)
    images = CI["jobs"]["images"]
    assert "security" in images["needs"]
    for job in (security, images):
        assert DIGEST.search(job["env"]["TRIVY_IMAGE"]), "Trivy must run from a digest-pinned image"
    names = [s.get("name", "") for s in images["steps"]]
    scan = next(i for i, n in enumerate(names) if n.startswith("Scan the image"))
    assert scan < next(i for i, n in enumerate(names) if n.startswith("Push (stable"))
    assert "--exit-code 1" in images["steps"][scan]["run"]


def test_every_accepted_finding_has_a_reason_and_an_expiry():
    lines = (ROOT / ".trivyignore").read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if line and not line.startswith("#"):
            assert re.fullmatch(r"CVE-\d{4}-\d+ exp:\d{4}-\d{2}-\d{2}", line), line
            assert lines[i - 1].startswith("#"), f"no reason above {line}"
