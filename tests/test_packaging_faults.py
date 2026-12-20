"""check_packaging.py catches each unsafe packaging change (CI-08).

Each test copies the tracked packaging files to a temporary checkout, injects
one fault, and expects the check to fail with a message naming it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_packaging.py"
PACKAGING_FILES = [
    "pyproject.toml",
    "Dockerfile",
    "server.json",
    "examples/claude_desktop_config.json",
    "mcpb/manifest.json",
    "src/nz_openbank_mcp/__init__.py",
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
    ".cursor-plugin/marketplace.json",
    ".grok-plugin/marketplace.json",
    "plugin/.claude-plugin/plugin.json",
    "plugin/.mcp.json",
    "plugin/.codex-plugin/plugin.json",
    "plugin/codex-mcp.json",
    "plugin/.cursor-plugin/plugin.json",
    "plugin/.grok-plugin/plugin.json",
    "plugin/grok-mcp.json",
    "npm/package.json",
    "npm/bin/nz-openbank-mcp.js",
    "npm/bin/nz-openbank-mcp-http.js",
    "npm/lib/launch.js",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
]


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    for rel in PACKAGING_FILES:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, target)
    return tmp_path


def _check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this interpreter running a repo script
        [sys.executable, str(SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def _edit_json(path: Path, change: Callable[[Any], None]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _registry_env(data: Any, name: str) -> dict[str, Any]:
    return next(e for e in data["packages"][0]["environmentVariables"] if e["name"] == name)


def test_the_copied_checkout_passes(checkout: Path) -> None:
    result = _check(checkout)
    assert result.returncode == 0, result.stderr


def test_registry_read_only_default_must_stay_true(checkout: Path) -> None:
    _edit_json(
        checkout / "server.json",
        lambda d: _registry_env(d, "AKAHU_READ_ONLY").update(default="false"),
    )
    result = _check(checkout)
    assert result.returncode == 1
    assert "server.json: AKAHU_READ_ONLY default must be 'true'" in result.stderr


def test_registry_tokens_must_be_secret_without_default(checkout: Path) -> None:
    _edit_json(
        checkout / "server.json",
        lambda d: _registry_env(d, "AKAHU_USER_TOKEN").update(isSecret=False, default="x"),
    )
    result = _check(checkout)
    assert result.returncode == 1
    assert "server.json: AKAHU_USER_TOKEN must be isSecret" in result.stderr
    assert "AKAHU_USER_TOKEN is secret and must not have a default" in result.stderr


def test_sensitive_user_config_must_not_have_a_default(checkout: Path) -> None:
    _edit_json(
        checkout / "plugin/.claude-plugin/plugin.json",
        lambda d: d["userConfig"]["akahu_app_token"].update(default="app_token_x"),
    )
    result = _check(checkout)
    assert result.returncode == 1
    assert "akahu_app_token is sensitive and must not have a default" in result.stderr


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("AKAHU_READ_ONLY=true", "AKAHU_READ_ONLY=false"),
        ("AKAHU_AUTOMATION_BYPASS=false", "AKAHU_AUTOMATION_BYPASS=true"),
    ],
)
def test_dockerfile_must_keep_safe_defaults(checkout: Path, old: str, new: str) -> None:
    dockerfile = checkout / "Dockerfile"
    dockerfile.write_text(dockerfile.read_text(encoding="utf-8").replace(old, new), "utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert f"Dockerfile: ENV must set {old} in the final stage" in result.stderr


@pytest.mark.parametrize(
    "extra",
    [
        "\nENV AKAHU_READ_ONLY=false\n",
        "\nENV AKAHU_AUTOMATION_BYPASS=true\n",
    ],
)
def test_dockerfile_later_override_is_caught(checkout: Path, extra: str) -> None:
    dockerfile = checkout / "Dockerfile"
    dockerfile.write_text(dockerfile.read_text(encoding="utf-8") + extra, "utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert "Dockerfile: ENV must set" in result.stderr


def test_dockerfile_safe_env_only_in_build_stage_is_caught(checkout: Path) -> None:
    dockerfile = checkout / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    first_from = text.index("FROM ")
    second_from = text.index("FROM ", first_from + 1)
    final = text[second_from:]
    final = final.replace("AKAHU_READ_ONLY=true", "AKAHU_X=1")
    stage1 = text[:second_from] + "ENV AKAHU_READ_ONLY=true\n"
    dockerfile.write_text(stage1 + final, "utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert "AKAHU_READ_ONLY=true in the final stage" in result.stderr


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        # uv sync building and installing the project itself.
        (
            "uv sync --frozen --no-dev --no-install-project --no-build",
            "uv sync --frozen --no-dev --no-editable",
            "uv sync needs --no-build --no-install-project",
        ),
        (
            "uv sync --frozen --no-dev --no-install-project --no-build",
            "uv sync --frozen --no-dev --no-install-project",
            "uv sync needs --no-build",
        ),
        (
            '--no-deps --no-build "$wheel"',
            '--no-deps "$wheel"',
            "uv pip install needs --no-build",
        ),
        (
            '--no-deps --no-build "$wheel"',
            '--no-deps --no-build --build "$wheel"',
            "uv --build undoes --no-build",
        ),
    ],
)
def test_dockerfile_must_not_build_the_package(
    checkout: Path, old: str, new: str, message: str
) -> None:
    dockerfile = checkout / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    assert text.count(old) == 1
    dockerfile.write_text(text.replace(old, new), "utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert f"Dockerfile: {message}" in result.stderr


ANCHOR = "COPY pyproject.toml uv.lock ./\n"


def _add_after_anchor(checkout: Path, extra: str) -> subprocess.CompletedProcess[str]:
    dockerfile = checkout / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    assert text.count(ANCHOR) == 1
    dockerfile.write_text(text.replace(ANCHOR, ANCHOR + extra), "utf-8")
    return _check(checkout)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        # uv commands outside the allowlist, however they are spelled.
        ("RUN uv build --wheel\n", "uv build is not allowed"),
        ("RUN uv -q build\n", "uv build is not allowed"),
        ("RUN uv --cache-dir /tmp/c lock\n", "uv /tmp/c lock is not allowed"),
        ("RUN true && uv run nz-openbank-mcp --help\n", "uv run nz-openbank-mcp is not allowed"),
        ("RUN uv tool install hatch\n", "uv tool install is not allowed"),
        ("RUN uv add hatchling\n", "uv add hatchling is not allowed"),
        ("RUN uv remove httpx\n", "uv remove httpx is not allowed"),
        ("RUN uv version --bump patch\n", "uv version patch is not allowed"),
        ("RUN uv pip wheel .\n", "uv pip wheel is not allowed"),
        ("RUN uv pip compile pyproject.toml\n", "uv pip compile is not allowed"),
        ("RUN uv pip sync /tmp/req.txt\n", "uv pip sync is not allowed"),
        ("RUN uv --no-cache sync --frozen\n", "uv sync needs --no-build --no-install-project"),
        ('RUN ["uv", "sync", "--frozen"]\n', "uv sync needs --no-build --no-install-project"),
        ("RUN x=$(uv build)\n", "uv build is not allowed"),
        ("RUN true & uv build\n", "uv build is not allowed"),
        ("ONBUILD RUN uv build\n", "uv build is not allowed"),
        ("RUN echo hi \\\n# a comment\n    && uv build\n", "uv build is not allowed"),
        ("RUN echo hi \\\n\n    && uv build\n", "uv build is not allowed"),
        # Programs and wrappers outside the allowlist.
        ("RUN uvx hatch build\n", "RUN uses uvx, which this check does not allow"),
        ("RUN hatch build\n", "RUN uses hatch, which this check does not allow"),
        ("RUN pyproject-build\n", "RUN uses pyproject-build, which"),
        ("RUN pip install --no-build .\n", "RUN uses pip, which"),
        ("RUN pip3 install .\n", "RUN uses pip3, which"),
        ("RUN pipx run build\n", "RUN uses pipx, which"),
        ("RUN sudo uv build\n", "RUN uses sudo, which"),
        ("RUN /usr/bin/env uv build\n", "RUN uses /usr/bin/env, which"),
        ("RUN timeout 600 uv build\n", "RUN uses timeout, which"),
        ("RUN ls | xargs uv build\n", "RUN uses ls, which"),
        ('RUN sh -c "uv sync"\n', "RUN uses sh, which"),
        ("RUN bash -lc 'uv build'\n", "RUN uses bash, which"),
        ('RUN ["/bin/sh", "-c", "uv build"]\n', "RUN uses /bin/sh, which"),
        # python may only run inline code.
        ("RUN python -m build\n", "python may only run -c code"),
        ("RUN python3 -mpip install .\n", "python may only run -c code"),
        ("RUN python -m hatchling build\n", "python may only run -c code"),
        ("RUN python setup.py bdist_wheel\n", "python may only run -c code"),
        # Constructs the check cannot read.
        ("RUN <<EOF\nuv sync\nEOF\n", "RUN may not use <<"),
        ("RUN bash <<EOF\nuv build\nEOF\n", "RUN may not use <<"),
        ('RUN echo "$(python -m build /ctx)"\n', "RUN may not use $( or ` inside quotes"),
        ('RUN echo "`pip install /ctx`"\n', "RUN may not use $( or ` inside quotes"),
        # Ways to change what an allowed command runs.
        ('SHELL ["pip", "install", "/ctx"]\nRUN echo\n', "SHELL changes what RUN executes"),
        ("ENV PATH=/ctx/bin:$PATH\nRUN uv pip check\n", "RUN after ENV PATH in the same stage"),
        (
            "RUN PATH=/ctx/bin uv sync --frozen --no-install-project --no-build\n",
            "RUN may not set PATH",
        ),
    ],
)
def test_dockerfile_extra_build_step_is_caught(checkout: Path, extra: str, message: str) -> None:
    result = _add_after_anchor(checkout, extra)
    assert result.returncode == 1
    assert f"Dockerfile: {message}" in result.stderr


@pytest.mark.parametrize(
    "extra",
    [
        "RUN useradd -m build app\n",
        'RUN echo "see uvx docs and pip install notes"\n',
        'RUN echo "x; pip install it first (later)" >&2\n',
        "RUN uv --version && uv pip check\n",
        "RUN uv pip list --python /app/.venv/bin/python\n",
        "RUN set -eu; if [ -n x ]; then echo ok; fi\n",
        'RUN msg="a b"; echo "$msg"\n',
        "RUN [ -f /app/pyproject.toml ] || exit 1\n",
        "RUN echo x 2>/dev/null\n",
        "RUN 2>/dev/null echo x\n",
    ],
)
def test_dockerfile_harmless_run_is_not_flagged(checkout: Path, extra: str) -> None:
    result = _add_after_anchor(checkout, extra)
    assert result.returncode == 0, result.stderr


def test_dockerfile_escape_directive_is_refused(checkout: Path) -> None:
    dockerfile = checkout / "Dockerfile"
    dockerfile.write_text("# escape=`\n" + dockerfile.read_text(encoding="utf-8"), "utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert "Dockerfile: the escape directive is not supported" in result.stderr


def test_claude_marketplace_must_point_at_plugin(checkout: Path) -> None:
    shutil.copytree(checkout / "plugin", checkout / "other-plugin")
    _edit_json(
        checkout / ".claude-plugin/marketplace.json",
        lambda d: d["plugins"][0].update(source="./other-plugin"),
    )
    result = _check(checkout)
    assert result.returncode == 1
    assert "plugin source './other-plugin' must be the plugin/ directory" in result.stderr


def test_example_must_be_pinned(checkout: Path) -> None:
    _edit_json(
        checkout / "examples/claude_desktop_config.json",
        lambda d: d["mcpServers"]["nz-openbank"].update(args=["nz-openbank-mcp"]),
    )
    result = _check(checkout)
    assert result.returncode == 1
    assert "examples/claude_desktop_config.json: nz-openbank: launch must be uvx" in result.stderr


def test_example_must_keep_safe_values_and_placeholders(checkout: Path) -> None:
    def unsafe(d: Any) -> None:
        env = d["mcpServers"]["nz-openbank"]["env"]
        env["AKAHU_READ_ONLY"] = "false"
        env["AKAHU_USER_TOKEN"] = "user_token_real"

    _edit_json(checkout / "examples/claude_desktop_config.json", unsafe)
    result = _check(checkout)
    assert "AKAHU_READ_ONLY must be 'true'" in result.stderr
    assert "AKAHU_USER_TOKEN must be a placeholder" in result.stderr


def test_registry_missing_and_undeclared_entries_fail(checkout: Path) -> None:
    def change(d: Any) -> None:
        env = d["packages"][0]["environmentVariables"]
        env[:] = [e for e in env if e["name"] not in {"AKAHU_READ_ONLY", "AKAHU_USER_TOKEN"}]
        env.append({"name": "AKAHU_BASE_URL", "format": "string"})

    _edit_json(checkout / "server.json", change)
    result = _check(checkout)
    assert result.returncode == 1
    assert "server.json: AKAHU_READ_ONLY is a declared setting but is missing" in result.stderr
    assert "server.json: AKAHU_USER_TOKEN is a declared setting but is missing" in result.stderr
    assert "server.json: AKAHU_BASE_URL is not a declared setting" in result.stderr


def test_example_missing_and_undeclared_entries_fail(checkout: Path) -> None:
    def change(d: Any) -> None:
        env = d["mcpServers"]["nz-openbank"]["env"]
        del env["AKAHU_READ_ONLY"]
        del env["AKAHU_USER_TOKEN"]
        env["AKAHU_BASE_URL"] = "https://example.com"

    _edit_json(checkout / "examples/claude_desktop_config.json", change)
    result = _check(checkout)
    assert result.returncode == 1
    assert "AKAHU_READ_ONLY must be 'true', got None" in result.stderr
    assert "AKAHU_USER_TOKEN must be a placeholder" in result.stderr
    assert "env AKAHU_BASE_URL is not a declared setting" in result.stderr


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d.update(dependencies={"left-pad": "1.3.0"}),
            "'dependencies' is not allowed",
        ),
        (lambda d: d.update(scripts={"postinstall": "node x.js"}), "'scripts' is not allowed"),
        (
            lambda d: d.update(publishConfig={"provenance": False}),
            "'publishConfig' is not allowed",
        ),
        (lambda d: d.update(version="9.9.9"), "version must be '0."),
        (lambda d: d.update(mcpName="io.github.someone/else"), "mcpName must be"),
        (lambda d: d["bin"].update(extra="bin/extra.js"), "bin must be"),
        (lambda d: d["files"].append("test/"), "files must be"),
        (
            lambda d: d["repository"].update(url="git+https://github.com/x/y.git"),
            "repository.url must be",
        ),
    ],
)
def test_npm_package_must_stay_a_bare_launcher(
    checkout: Path, change: Callable[[Any], None], message: str
) -> None:
    _edit_json(checkout / "npm/package.json", change)
    result = _check(checkout)
    assert result.returncode == 1
    assert f"npm/package.json: {message}" in result.stderr


@pytest.mark.parametrize("name", [".npmrc", "package-lock.json", ".npmignore"])
def test_npm_config_and_lock_files_are_refused(checkout: Path, name: str) -> None:
    (checkout / "npm" / name).write_text("{}", encoding="utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert f"npm/{name} must not exist" in result.stderr


@pytest.mark.parametrize(
    ("rel", "old", "new", "message"),
    [
        (
            "npm/lib/launch.js",
            "{ stdio: 'inherit', windowsHide: true }",
            "{ stdio: 'inherit', windowsHide: true, ...{ shell: true } }",
            "must not start uvx through a shell",
        ),
        (
            "npm/lib/launch.js",
            "spawn(uvx, uvxArgs(entry, args),",
            "spawn('uvx', uvxArgs(entry, args),",
            "must contain 'spawn(uvx, uvxArgs(entry, args),'",
        ),
        (
            "npm/bin/nz-openbank-mcp-http.js",
            ".run('nz-openbank-mcp-http')",
            ".run('nz-openbank-mcp')",
            "must call require('../lib/launch.js').run('nz-openbank-mcp-http')",
        ),
    ],
)
def test_npm_launcher_must_run_the_pinned_release(
    checkout: Path, rel: str, old: str, new: str, message: str
) -> None:
    path = checkout / rel
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert message in result.stderr


def test_registry_must_list_pypi_and_npm_at_the_release_version(checkout: Path) -> None:
    def change(d: Any) -> None:
        d["packages"][1].update(version="0.0.1", runtimeHint="node")
        d["packages"].append(dict(d["packages"][0], registryType="oci"))

    _edit_json(checkout / "server.json", change)
    result = _check(checkout)
    assert result.returncode == 1
    assert "server.json: packages must be one each of ['npm', 'pypi']" in result.stderr
    assert "server.json: npm package must be nz-openbank-mcp 0." in result.stderr
    assert "npm package must use https://registry.npmjs.org with runtimeHint 'npx'" in (
        result.stderr
    )


def test_root_npmrc_is_refused(checkout: Path) -> None:
    (checkout / ".npmrc").write_text("registry=https://example.invalid/", encoding="utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert ".npmrc must not exist at the repo root" in result.stderr


def test_ci_dry_run_must_use_the_release_node_pin(checkout: Path) -> None:
    path = checkout / ".github/workflows/release.yml"
    text = path.read_text(encoding="utf-8")
    assert text.count('NPM_NODE_VERSION: "') == 1
    path.write_text(text.replace('NPM_NODE_VERSION: "', 'NPM_NODE_VERSION: "1'), encoding="utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert "the npm publish dry run must use Node 1" in result.stderr


def test_release_node_pin_must_be_exact(checkout: Path) -> None:
    path = checkout / ".github/workflows/release.yml"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace('NPM_NODE_VERSION: "24.16.0"', 'NPM_NODE_VERSION: "lts/*"'), encoding="utf-8"
    )
    result = _check(checkout)
    assert result.returncode == 1
    assert "NPM_NODE_VERSION must pin an exact Node version" in result.stderr


# Each case breaks release.yml in one place; the old text must occur exactly once.
RELEASE_SIGNING_FAULTS = [
    pytest.param(
        'COSIGN_VERSION: "3.1.6"',
        'COSIGN_VERSION: "latest"',
        "COSIGN_VERSION must pin",
        id="cosign-version",
    ),
    pytest.param(
        "COSIGN_SHA256: 318a99ade",
        "COSIGN_SHA256: X18a99ade",
        "COSIGN_SHA256 must pin",
        id="cosign-sha",
    ),
    pytest.param(
        '$RUNNER_TEMP/cosign" | sha256sum',
        '$RUNNER_TEMP/cosign" | cat',
        "sha256sum --check --strict",
        id="cosign-check-removed",
    ),
    pytest.param(
        'cosign" | sha256sum --check --strict\n',
        'cosign" | sha256sum --check --strict || true\n',
        "sign must contain 'echo \"$COSIGN_SHA256",
        id="cosign-check-or-true",
    ),
    pytest.param(
        "cosign sign-blob --yes", "echo sign-blob --yes", "cosign sign-blob", id="sign-blob"
    ),
    pytest.param(
        'cosign verify-blob --bundle "signatures/',
        'echo --bundle "signatures/',
        "cosign verify-blob",
        id="verify-blob",
    ),
    pytest.param(
        "CERT_ISSUER: https://token.actions.githubusercontent.com\n",
        "CERT_ISSUER: https://example.invalid\n",
        "sign must contain 'CERT_ISSUER:",
        id="cert-issuer",
    ),
    pytest.param(
        "release.yml@${{ github.ref }}\n",
        "release.yml@refs/heads/main\n",
        "sign must contain 'CERT_IDENTITY:",
        id="cert-identity",
    ),
    pytest.param(
        '--certificate-identity "$CERT_IDENTITY"',
        '--certificate-identity-regexp ".*"',
        "sign must contain '--certificate-oidc-issuer",
        id="identity-flag",
    ),
    pytest.param(
        "subject-path: dist/*\n",
        "subject-path: dist/*.mcpb\n",
        "subject-path: dist/*",
        id="attest-subjects",
    ),
    pytest.param(
        "      id-token: write # OIDC token for PyPI Trusted Publishing\n",
        "      id-token: write # OIDC token for PyPI Trusted Publishing\n      contents: write\n",
        "job publish must not hold both id-token: write and contents: write",
        id="oidc-and-write",
    ),
    pytest.param(
        "      contents: read\n      id-token: write # keyless",
        "      contents: write\n      id-token: write # keyless",
        "sign must not have contents: write",
        id="sign-contents-write",
    ),
    pytest.param(
        "    needs: [build, build-mcpb, publish, publish-npm]\n    if: inputs.publish\n",
        "    needs: [build, build-mcpb, publish, publish-npm]\n",
        "sign must run only with if: inputs.publish",
        id="sign-if-removed",
    ),
    pytest.param(
        "    needs: [build, build-mcpb, publish, publish-npm]\n    if: inputs.publish\n",
        "    needs: [build, build-mcpb, publish, publish-npm]\n    if: always()\n",
        "sign must not run on the condition 'if: always()'",
        id="sign-if-always",
    ),
    pytest.param(
        "      contents: write # create the Release and attach its assets\n",
        "      contents: write # create the Release and attach its assets\n      id-token: write\n",
        "github-release must not have the id-token permission",
        id="release-id-token",
    ),
    pytest.param(
        "      contents: write # create the Release and attach its assets\n",
        "      contents: write # create the Release and attach its assets\n"
        "      attestations: write\n",
        "github-release must not have the attestations permission",
        id="release-attestations",
    ),
    pytest.param(
        "    permissions:\n      contents: write # create the Release and attach its assets\n",
        "    permissions: write-all\n",
        "github-release must not use write-all",
        id="release-write-all",
    ),
    pytest.param(
        "needs: [build, build-mcpb, publish, publish-npm, sign]",
        "needs: [build, build-mcpb, publish, publish-npm]",
        "github-release must need sign",
        id="release-needs-sign",
    ),
    pytest.param(
        "      - name: sign every release file\n",
        "      - name: sign every release file\n        continue-on-error: true\n",
        "sign must not use continue-on-error",
        id="sign-continue-on-error",
    ),
    pytest.param(
        "      - name: release files match the sign job's manifest\n",
        "      - name: release files match the sign job's manifest\n        if: false\n",
        "github-release must not run on the condition 'if: false'",
        id="manifest-if-false",
    ),
    pytest.param(
        "MANIFEST: ${{ needs.sign.outputs.manifest }}",
        "MANIFEST: ${{ needs.build.outputs.manifest }}",
        "github-release must contain 'MANIFEST:",
        id="manifest-source",
    ),
    pytest.param(
        'sha256sum --check --strict "$RUNNER_TEMP/manifest.sha256"',
        'sha256sum --check "$RUNNER_TEMP/manifest.sha256"',
        "manifest.sha256",
        id="manifest-not-strict",
    ),
    pytest.param(
        'dist/* signatures/* --repo "$GITHUB_REPOSITORY"',
        'dist/* --repo "$GITHUB_REPOSITORY"',
        "dist/* signatures/*",
        id="signatures-not-attached",
    ),
    pytest.param(
        "--verify-tag --draft", "--verify-tag", "--verify-tag --draft", id="draft-dropped"
    ),
    pytest.param(
        '--repo "$GITHUB_REPOSITORY" --clobber\n',
        '--repo "$GITHUB_REPOSITORY"\n',
        "--clobber",
        id="upload-without-clobber",
    ),
    pytest.param(
        'if grep -qx published <<<"$states"; then\n',
        "if [ -z published ]; then\n",
        "github-release must contain 'if grep -qx published",
        id="published-not-refused",
    ),
    pytest.param(
        'if .draft == true then "draft" else "published" end',
        'if .draft == false then "published" else "draft" end',
        "select(.tag_name == $tag)",
        id="unknown-state-counted-as-draft",
    ),
    pytest.param(
        'if [ "$drafts" -eq 0 ]; then\n',
        "if true; then\n",
        'github-release must contain \'if [ "$drafts" -eq 0 ]',
        id="create-even-with-a-draft",
    ),
    pytest.param(
        'if [ "$drafts" -gt 1 ]; then\n',
        'if [ "$drafts" -gt 9 ]; then\n',
        'github-release must contain \'if [ "$drafts" -gt 1 ]',
        id="several-drafts-allowed",
    ),
    pytest.param(
        'if [ "$attached" != "$expected" ]; then\n',
        "if false; then\n",
        'github-release must contain \'if [ "$attached" != "$expected" ]',
        id="draft-files-not-checked",
    ),
    pytest.param(
        'gh release edit "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" --draft=false --latest',
        'echo "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" --draft=false --latest',
        "github-release must run gh release edit exactly once, not 0",
        id="never-published",
    ),
    pytest.param(
        'immutable. Nothing was changed." >&2\n            exit 1\n',
        'immutable. Nothing was changed." >&2\n            true\n',
        "github-release must contain 'if grep -qx published",
        id="published-guard-without-exit",
    ),
    pytest.param(
        'then re-run this job." >&2\n            exit 1\n',
        'then re-run this job." >&2\n            true\n',
        'github-release must contain \'if [ "$drafts" -gt 1 ]',
        id="drafts-guard-without-exit",
    ),
    pytest.param(
        '<(echo "$attached") >&2 || true\n            exit 1\n',
        '<(echo "$attached") >&2 || true\n            true\n',
        'github-release must contain \'if [ "$attached" != "$expected" ]',
        id="asset-guard-without-exit",
    ),
    pytest.param(
        "attached=$(gh release view",
        'attached="$expected"; unused=$(gh release view',
        "github-release must contain 'attached=$(gh release view",
        id="attached-from-local-files",
    ),
    pytest.param(
        '          if grep -qx published <<<"$states"; then\n',
        '          states=""\n          if grep -qx published <<<"$states"; then\n',
        "github-release must set $states exactly once, not 2",
        id="states-forced-empty",
    ),
    pytest.param(
        '          drafts=$(grep -cx draft <<<"$states" || true)\n',
        '          drafts=$(grep -cx draft <<<"$states" || true)\n          drafts+=1\n',
        "github-release must set $drafts exactly once, not 2",
        id="drafts-appended",
    ),
    pytest.param(
        "        run: |\n          set -euo pipefail\n          states=",
        "        run: |\n          states=",
        "github-release must run 'set -euo pipefail",
        id="release-step-without-set-e",
    ),
    pytest.param(
        'states=$(gh api --paginate "repos',
        'states=$(gh api "repos',
        "github-release must contain 'states=$(gh api --paginate",
        id="listing-without-paginate",
    ),
    pytest.param(
        "releases?per_page=100",
        "releases?per_page=1",
        "github-release must contain 'states=$(gh api --paginate",
        id="listing-one-page-of-one",
    ),
    pytest.param(
        '          gh release upload "$GITHUB_REF_NAME"',
        '          curl -X PATCH "https://api.github.com/repos/$GITHUB_REPOSITORY/releases/1"\n'
        '          gh release upload "$GITHUB_REF_NAME"',
        "github-release must not run curl or wget",
        id="curl-write",
    ),
]


@pytest.mark.parametrize(("old", "new", "message"), RELEASE_SIGNING_FAULTS)
def test_release_must_sign_every_attached_file(
    checkout: Path, old: str, new: str, message: str
) -> None:
    path = checkout / ".github/workflows/release.yml"
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert message in result.stderr


GITHUB_RELEASE_PERMISSIONS = (
    "    permissions:\n      contents: write # create the Release and attach its assets\n"
)
MANIFEST_STEP = "      - name: release files match the sign job's manifest\n"

# Ways around a naive parser: flow-style, quoted or workflow-level permissions,
# other conditions, set +e, a shell override and needles hidden in comments.
# Each edit's old text must occur exactly once.
RELEASE_PARSER_FAULTS = [
    pytest.param(
        [(MANIFEST_STEP, MANIFEST_STEP + "        if: ${{ !inputs.publish }}\n")],
        "github-release must have no condition but if: inputs.publish",
        id="step-if-not-publish",
    ),
    pytest.param(
        [(GITHUB_RELEASE_PERMISSIONS, "    permissions: { contents: write, id-token: write }\n")],
        "job github-release must list permissions one per line",
        id="flow-style-permissions",
    ),
    pytest.param(
        [
            (GITHUB_RELEASE_PERMISSIONS, ""),
            (
                "permissions:\n  contents: read\n\n",
                "permissions:\n  contents: write\n  id-token: write\n\n",
            ),
        ],
        "workflow-level permissions must be exactly contents: read",
        id="workflow-level-write",
    ),
    pytest.param(
        [
            (
                "        env:\n          MANIFEST: ${{ needs.sign.outputs.manifest }}\n",
                "        # MANIFEST: ${{ needs.sign.outputs.manifest }}\n"
                "        env:\n          X: y\n",
            ),
            (
                '          sha256sum --check --strict "$RUNNER_TEMP/manifest.sha256"\n',
                '          # sha256sum --check --strict "$RUNNER_TEMP/manifest.sha256"\n',
            ),
        ],
        "github-release must contain 'MANIFEST:",
        id="needles-in-comment-lines",
    ),
    pytest.param(
        [("subject-path: dist/*\n", "subject-path: dist/*.mcpb # subject-path: dist/*\n")],
        "sign must contain 'subject-path: dist/*",
        id="needle-in-trailing-comment",
    ),
    pytest.param(
        [
            (
                '          curl -fsSL --retry 3 -o "$RUNNER_TEMP/cosign"',
                '          set +e\n          curl -fsSL --retry 3 -o "$RUNNER_TEMP/cosign"',
            )
        ],
        "sign must not turn off set -e",
        id="set-plus-e",
    ),
    pytest.param(
        [
            (
                '          curl -fsSL --retry 3 -o "$RUNNER_TEMP/cosign"',
                '          set +o errexit\n          curl -fsSL --retry 3 -o "$RUNNER_TEMP/cosign"',
            )
        ],
        "sign must not turn off set -e",
        id="set-plus-o-errexit",
    ),
    pytest.param(
        [
            (
                "      - name: sign every release file\n",
                "      - name: sign every release file\n        shell: bash {0}\n",
            )
        ],
        "sign must not override the step shell",
        id="shell-override",
    ),
    pytest.param(
        [
            (
                "      contents: read\n      id-token: write # keyless",
                "      contents: 'write'\n      id-token: write # keyless",
            )
        ],
        "job sign must not hold both id-token: write and contents: write",
        id="quoted-write",
    ),
    pytest.param(
        [(MANIFEST_STEP, MANIFEST_STEP + "        'if': false\n")],
        "'if': false",
        id="quoted-if-key",
    ),
]

SIGN_CONTENTS = "      contents: read\n      id-token: write # keyless"
WORKFLOW_PERMISSIONS = "permissions:\n  contents: read\n\n"
COSIGN_DOWNLOAD = '          curl -fsSL --retry 3 -o "$RUNNER_TEMP/cosign"'

# YAML spellings the text checks would otherwise misread.
RELEASE_PARSER_FAULTS += [
    pytest.param(
        [(GITHUB_RELEASE_PERMISSIONS, GITHUB_RELEASE_PERMISSIONS + "      'id-token': write\n")],
        "must not use quoted keys",
        id="quoted-id-token-key",
    ),
    pytest.param(
        [(SIGN_CONTENTS, '      "contents": write\n      id-token: write # keyless')],
        "must not use quoted keys",
        id="quoted-contents-key",
    ),
    pytest.param(
        [(SIGN_CONTENTS, "      contents: !!str write\n      id-token: write # keyless")],
        "must not use YAML tags, anchors or aliases",
        id="yaml-tag",
    ),
    pytest.param(
        [(GITHUB_RELEASE_PERMISSIONS, GITHUB_RELEASE_PERMISSIONS + "      id-token : write\n")],
        "must not use a space before a key's colon",
        id="space-before-colon",
    ),
    pytest.param(
        [(WORKFLOW_PERMISSIONS, "permissions:\n  contents: read\n\n  id-token: write\n\n")],
        "workflow-level permissions must be exactly contents: read",
        id="workflow-permission-after-blank-line",
    ),
    pytest.param(
        [(WORKFLOW_PERMISSIONS, "permissions:\n  contents: read\n# note\n  id-token: write\n\n")],
        "workflow-level permissions must be exactly contents: read",
        id="workflow-permission-after-comment-line",
    ),
    pytest.param(
        [(COSIGN_DOWNLOAD, "          set -u +e\n" + COSIGN_DOWNLOAD)],
        "sign must not turn off set -e",
        id="set-minus-u-plus-e",
    ),
    pytest.param(
        [(COSIGN_DOWNLOAD, "          set +eu\n" + COSIGN_DOWNLOAD)],
        "sign must not turn off set -e",
        id="set-plus-eu",
    ),
    pytest.param(
        [(COSIGN_DOWNLOAD, "          true; set +e\n" + COSIGN_DOWNLOAD)],
        "sign must not turn off set -e",
        id="set-plus-e-after-separator",
    ),
]


REFUSE_PUBLISHED = (
    '          if grep -qx published <<<"$states"; then\n'
    '            echo "Release blocked: $GITHUB_REF_NAME already has a published release,'
    ' which is immutable. Nothing was changed." >&2\n'
    "            exit 1\n"
    "          fi\n"
)
UPLOAD = (
    '          gh release upload "$GITHUB_REF_NAME" dist/* signatures/*'
    ' --repo "$GITHUB_REPOSITORY" --clobber\n'
)
LIST_RELEASES = (
    '          states=$(gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100" \\\n'
)
PUBLISH = (
    '          gh release edit "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY"'
    " --draft=false --latest"
)

# Ways to write to a release before the published check, more than once, or
# outside the create, upload and edit commands.
RELEASE_PARSER_FAULTS += [
    pytest.param(
        [(REFUSE_PUBLISHED, ""), (UPLOAD, UPLOAD + REFUSE_PUBLISHED)],
        "github-release must run 'drafts=$(grep -cx draft",
        id="published-check-after-upload",
    ),
    pytest.param(
        [(PUBLISH, "          true\n"), (UPLOAD, PUBLISH + "\n" + UPLOAD)],
        "github-release must run 'gh release edit",
        id="publish-before-upload",
    ),
    pytest.param(
        [(LIST_RELEASES, UPLOAD + LIST_RELEASES)],
        "github-release must run gh release upload exactly once, not 2",
        id="upload-before-published-check",
    ),
    pytest.param(
        [(UPLOAD, UPLOAD + '          gh release delete "$GITHUB_REF_NAME" --yes\n')],
        "github-release must not run gh release delete",
        id="release-delete",
    ),
    pytest.param(
        [(UPLOAD, UPLOAD + '          gh release delete-asset "$GITHUB_REF_NAME" x --yes\n')],
        "github-release must not run gh release delete-asset",
        id="release-delete-asset",
    ),
    pytest.param(
        [(UPLOAD, '          gh  release \\\n            create "$GITHUB_REF_NAME"\n' + UPLOAD)],
        "github-release must run gh release create exactly once, not 2",
        id="second-create-across-lines",
    ),
    pytest.param(
        [(UPLOAD, UPLOAD + '          gh api -X PATCH "repos/$GITHUB_REPOSITORY/releases/1"\n')],
        "github-release must call gh api read-only",
        id="gh-api-method",
    ),
    pytest.param(
        [(UPLOAD, UPLOAD + '          gh api -XPATCH "repos/$GITHUB_REPOSITORY/releases/1"\n')],
        "github-release must call gh api read-only",
        id="gh-api-method-joined",
    ),
    pytest.param(
        [
            (
                UPLOAD,
                UPLOAD + '          gh api "repos/$GITHUB_REPOSITORY/releases/1" --method=PATCH\n',
            )
        ],
        "github-release must call gh api read-only",
        id="gh-api-method-equals",
    ),
    pytest.param(
        [
            (
                UPLOAD,
                UPLOAD + '          gh api "repos/$GITHUB_REPOSITORY/releases/1" \\\n'
                "            -F draft=false\n",
            )
        ],
        "github-release must call gh api read-only",
        id="gh-api-field-on-next-line",
    ),
    pytest.param(
        [
            (
                UPLOAD,
                '          # gh release upload "$GITHUB_REF_NAME" dist/* signatures/*'
                ' --repo "$GITHUB_REPOSITORY" --clobber\n'
                '          gh release upload "$GITHUB_REF_NAME" dist/* signatures/*'
                ' --repo "$GITHUB_REPOSITORY"\n',
            )
        ],
        "--clobber",
        id="clobber-only-in-comment",
    ),
]


@pytest.mark.parametrize(("edits", "message"), RELEASE_PARSER_FAULTS)
def test_release_signing_guards_resist_parser_tricks(
    checkout: Path, edits: list[tuple[str, str]], message: str
) -> None:
    path = checkout / ".github/workflows/release.yml"
    text = path.read_text(encoding="utf-8")
    for old, new in edits:
        assert text.count(old) == 1
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")
    result = _check(checkout)
    assert result.returncode == 1
    assert message in result.stderr


def test_comment_after_workflow_permissions_is_allowed(checkout: Path) -> None:
    path = checkout / ".github/workflows/release.yml"
    text = path.read_text(encoding="utf-8")
    assert text.count(WORKFLOW_PERMISSIONS) == 1
    path.write_text(
        text.replace(WORKFLOW_PERMISSIONS, "permissions:\n  contents: read\n  # read only\n\n"),
        encoding="utf-8",
    )
    assert _check(checkout).returncode == 0
