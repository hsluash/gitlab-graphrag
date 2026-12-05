from gitlab_graphrag.parse.chunking import FileCtx
from gitlab_graphrag.parse.gitlab_ci import is_ci_path, parse_ci

PIPELINE = """\
stages:
  - build
  - test
  - deploy

include:
  - local: /templates/common.yml
  - template: Python.gitlab-ci.yml
  - project: group/shared
    ref: v1
    file:
      - /a.yml
      - /b.yml
  - https://example.com/ci.yml

variables:
  X: "1"

.base:
  image: python:3.11
  stage: test

build-job:
  stage: build
  image:
    name: node:20
  script:
    - npm ci
    - - npm run build

unit:
  extends: .base
  needs:
    - build-job
    - job: lint
    - job: other
      project: group/other
  script:
    - !reference [.setup, script]
    - pytest
  rules:
    - if: $CI_COMMIT_BRANCH
    - when: manual

child:
  stage: deploy
  trigger:
    include: ci/child.yml
"""


def ctx(text, path=".gitlab-ci.yml"):
    return FileCtx("g/p", "c" * 40, "https://gitlab.com/g/p", path, "yaml", text.splitlines())


def parsed(text=PIPELINE, known=frozenset({"templates/common.yml"}), path=".gitlab-ci.yml"):
    config, chunks, error = parse_ci(ctx(text, path), set(known))
    assert error is None, error
    return config, chunks


def test_stages_jobs_and_hidden_templates():
    config, _ = parsed()
    assert config.stages == ["build", "test", "deploy"]
    names = {j.name: j for j in config.jobs}
    assert set(names) == {".base", "build-job", "unit", "child"}
    assert names[".base"].hidden and not names["unit"].hidden


def test_stage_and_image_are_inherited_through_extends():
    config, _ = parsed()
    unit = {j.name: j for j in config.jobs}["unit"]
    assert unit.stage == "test" and unit.image == "python:3.11"
    assert unit.extends == [".base"]


def test_image_mapping_form_and_nested_script_lists():
    config, _ = parsed()
    build = {j.name: j for j in config.jobs}["build-job"]
    assert build.image == "node:20"
    assert build.script == ["npm ci", "npm run build"]


def test_needs_keep_local_jobs_and_drop_cross_project_ones():
    config, _ = parsed()
    unit = {j.name: j for j in config.jobs}["unit"]
    assert unit.needs == ["build-job", "lint"]
    assert unit.rules_count == 2


def test_reference_tags_do_not_break_parsing():
    config, _ = parsed()
    unit = {j.name: j for j in config.jobs}["unit"]
    assert unit.script[0].startswith("!reference") and unit.script[1] == "pytest"


def test_child_pipeline_trigger_is_captured():
    config, _ = parsed()
    child = {j.name: j for j in config.jobs}["child"]
    assert child.triggers and child.trigger_include == ["ci/child.yml"]


def test_includes_resolve_local_files_and_mark_the_rest_external():
    config, _ = parsed()
    kinds = {(i.kind, i.target): i for i in config.includes}
    assert kinds[("local", "/templates/common.yml")].resolved_path == "templates/common.yml"
    template = kinds[("template", "Python.gitlab-ci.yml")]
    assert not template.resolved  # GitLab's built-in template is not in the repo
    assert kinds[("project", "/a.yml")].project == "group/shared"
    assert kinds[("project", "/b.yml")].ref == "v1"
    assert kinds[("remote", "https://example.com/ci.yml")].kind == "remote"


def test_each_job_is_a_chunk_with_its_own_line_range():
    _, chunks = parsed()
    by_job = {c.job: c for c in chunks if c.job and c.job != "(pipeline settings)"}
    unit = by_job["unit"]
    text = PIPELINE.splitlines()
    assert text[unit.start_line - 1] == "unit:"
    assert "pytest" in unit.text and "build-job:" not in unit.text
    assert unit.kind == "ci_job"
    assert any(c.name == "(pipeline settings)" for c in chunks)


def test_job_without_stage_defaults_to_test():
    config, _ = parsed("test:\n  services:\n  - postgres:alpine\n  script:\n  - pytest\n")
    assert config.jobs[0].stage == "test"


def test_template_only_include_file():
    config, _ = parsed("include:\n  - template: Python.gitlab-ci.yml")
    assert config.jobs == [] and not config.includes[0].resolved


def test_multi_document_component_file_is_parsed():
    text = (
        "spec:\n  inputs:\n    x:\n      default: a\n---\nbuild:\n  script: echo $[[ inputs.x ]]\n"
    )
    config, _ = parsed(text, path="templates/component.yml")
    assert [j.name for j in config.jobs] == ["build"]


def test_invalid_yaml_reports_an_error_instead_of_raising():
    config, chunks, error = parse_ci(ctx("a: [unclosed\n"), set())
    assert config is None and chunks == [] and error.startswith("yaml error")


def test_non_ci_yaml_is_not_treated_as_ci():
    compose = "services:\n  web:\n    image: nginx\n"
    config, _, error = parse_ci(ctx(compose, "docker-compose.yml"), set())
    assert config is None and error


def test_ci_path_detection():
    assert is_ci_path(".gitlab-ci.yml")
    assert is_ci_path("templates/gitlab-ci-python.yml")
    assert is_ci_path(".gitlab-ci-namespaced.yml")
    assert is_ci_path(".gitlab/ci/build.yml")
    assert not is_ci_path("docker-compose.yml")


def test_component_includes_expose_project_and_version():
    text = (
        "include:\n"
        "  - component: $CI_SERVER_FQDN/to-be-continuous/bash/gitlab-ci-bash@3\n"
        "  - component: gitlab.com/group/sub/proj/comp@1.2.0\n"
    )
    config, _ = parsed(text)
    first, second = config.includes
    assert (first.kind, first.project, first.ref) == ("component", "to-be-continuous/bash", "3")
    assert (second.project, second.ref) == ("group/sub/proj", "1.2.0")
    assert first.target.startswith("$CI_SERVER_FQDN/")  # the original text is kept


def test_long_multiline_script_entries_are_clipped_to_their_first_line():
    long_block = "\n".join(f"      echo line {i}" for i in range(50))
    text = f"job:\n  script:\n    - |\n{long_block}\n    - " + "x" * 400 + "\n"
    config, chunks = parsed(text)
    script = config.jobs[0].script
    assert script[0] == "echo line 0\u2026"
    assert len(script[1]) == 240 and script[1].endswith("\u2026")
    assert "echo line 49" in chunks[0].text  # the full text is still searchable
