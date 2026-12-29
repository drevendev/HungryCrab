"""Source positions and scope boundaries for inert Action step observations."""

from __future__ import annotations

import pytest

from hungry_crab.action_steps import operations

WORKFLOW = ".github/workflows/release.yml"
PREFIX = "on: push\njobs:\n  package:\n    runs-on: ubuntu-latest\n    steps:\n"


@pytest.mark.parametrize("filename", ["action.yml", "action.yaml"])
def test_root_definition_and_concrete_steps_are_separate(filename: str) -> None:
    source = """name: Example
description: uv publish
runs:
  using: composite
  steps:
    - shell: bash
      run: |
        # Build distributions.
        set -euxo pipefail
        python -m build
        check-wheel-contents dist/
    - uses: pypa/gh-action-pypi-publish@v1
"""
    assert list(operations(filename, source.replace("\n", "\r\n"))) == [
        ("action-definition", 4),
        ("action-composite", 4),
        ("action-dist-build", 10),
        ("action-dist-inspect", 11),
    ]
    assert not list(operations("example/" + filename, source))
    assert not list(operations(WORKFLOW, source))
    assert not list(operations(filename, PREFIX + "      - run: uv build"))


def test_other_actions_are_declared_but_do_not_define_composite_steps() -> None:
    doc = "runs:\n  using: node24\n  steps:\n    - shell: sh\n      run: uv build"
    assert list(operations("action.yml", doc)) == [("action-definition", 2)]
    assert not list(operations("action.yml", doc.replace("node24", "${{ inputs.engine }}")))
    assert list(
        operations(
            "action.yml", doc.replace("node24", "composite").replace("shell: sh", "shell: python")
        )
    ) == [("action-definition", 2), ("action-composite", 2)]


@pytest.mark.parametrize(
    ("step", "kind"),
    [
        ("run: uv build --no-sources", "build"),
        ("run: python3.12 -m build --wheel", "build"),
        ("run: uvx --from build pyproject-build", "build"),
        ('run: uvx --from "twine==7.0.0" twine check --strict dist/*', "inspect"),
        ("run: python -m twine check dist/*", "inspect"),
        ("run: uvx check-wheel-contents@latest dist", "inspect"),
        ("run: wheel unpack dist/*.whl", "inspect"),
        ("run: auditwheel show dist/*.whl", "inspect"),
        ("run: uv publish", "publish"),
        ("uses: pypa/gh-action-pypi-publish@release/v1", "publish"),
        ("uses: pypa/cibuildwheel@v2.0.0", "build"),
    ],
)
def test_static_package_workflow(step: str, kind: str) -> None:
    assert list(operations(WORKFLOW, PREFIX + "      - " + step)) == [("workflow-dist-" + kind, 6)]


@pytest.mark.parametrize(
    "step",
    [
        "name: uv build\n        run: echo twine check",
        "run: uv build-extra",
        "run: uv build --help",
        "run: echo check-wheel-contents",
        "run: uvx --from other twine check dist/*",
        "run: uv build || exit 1",
        "run: python -m build ${{ inputs.options }}",
        "run: |\n          cat <<EOF\n          twine check dist/*\n          EOF",
        "run: |\n          python -m\n          build",
        "run: |\n          echo 'example\n          uv build\n          '",
        "run: >\n          twine\n          check dist/*",
        "uses: pypa/gh-action-pypi-publish-test@v1",
        "uses: pypa/gh-action-pypi-publish@${{ env.REF }}",
        "uses: pypa/cibuildwheel@v2\n        run: twine check dist/*",
        "if: ${{ inputs.build }}\n        run: uv build",
        "shell: python\n        run: uv build",
        "name: &cmd uv build\n        run: *cmd",
        "run: uv build\n        run: echo ok",
        "run: !custom uv build",
        "run: &cycle [*cycle]",
        "run: [",
    ],
)
def test_do_not_guess_steps_or_lines(step: str) -> None:
    assert not list(operations(WORKFLOW, PREFIX + "      - " + step))


def test_effective_working_directory_precedence_and_no_dynamic_fallback() -> None:
    source = """defaults:
  run:
    working-directory: project
jobs:
  scoped:
    defaults:
      run:
        working-directory: app
    steps:
      - run: npm test
        working-directory: ui
      - run: npm test
      - run: npm test
        working-directory: ${{ matrix.directory }}
  inherited:
    steps:
      - run: npm test
"""
    assert list(operations(WORKFLOW, source)) == [
        ("workflow-cwd", 11),
        ("workflow-cwd", 8),
        ("workflow-cwd", 3),
    ]


def test_scope_and_physical_limits() -> None:
    text = PREFIX + "      - run: uv build"
    assert not list(operations(WORKFLOW, text + "\n#" + "x" * (256 << 10)))
    assert not list(operations(WORKFLOW, text.replace("\n", "\u2028")))
    assert not list(operations(WORKFLOW, text + "\njobs: {}"))
    assert not list(operations(WORKFLOW, text.replace("steps:", "steps: !custom")))
    assert not list(operations(".github/workflows/demo/release.yml", text))
