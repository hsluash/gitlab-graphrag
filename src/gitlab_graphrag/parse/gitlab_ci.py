"""GitLab CI/CD YAML parsing: stages, jobs, `needs`, `extends`, `include`, child pipelines.

PyYAML's safe loader rejects GitLab's `!reference` tag, so a loader that accepts any
custom tag is used. Line ranges come from the YAML node marks, so each job is a chunk
that can be cited by line.
"""

from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath
from typing import Any

import yaml

from gitlab_graphrag.parse.chunking import FileCtx
from gitlab_graphrag.parse.models import Chunk, CiConfig, CiInclude, CiJob

_RESERVED = {
    "default",
    "include",
    "stages",
    "variables",
    "workflow",
    "image",
    "services",
    "cache",
    "before_script",
    "after_script",
    "spec",
}
_DEFAULT_STAGE = "test"  # GitLab's default when a job names no stage
_CI_NAME_PATTERNS = (".gitlab-ci*.yml", "*.gitlab-ci.yml", "gitlab-ci*.yml", ".gitlab-ci*.yaml")


class _CILoader(yaml.SafeLoader):
    """SafeLoader that tolerates GitLab's custom tags such as `!reference [job, script]`."""


def _any_tag(loader: yaml.SafeLoader, tag_suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return {"__tag__": tag_suffix, "value": loader.construct_sequence(node, deep=True)}
    if isinstance(node, yaml.MappingNode):
        return {"__tag__": tag_suffix, "value": loader.construct_mapping(node, deep=True)}
    return {"__tag__": tag_suffix, "value": loader.construct_scalar(node)}


_CILoader.add_multi_constructor("!", _any_tag)


def is_ci_path(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name
    if any(fnmatch.fnmatch(name, pattern) for pattern in _CI_NAME_PATTERNS):
        return True
    return p.parts[:1] == (".gitlab",) and p.suffix in {".yml", ".yaml"}


def looks_like_ci(data: Any) -> bool:
    """Content check for YAML files whose name does not say they are CI configuration."""
    if not isinstance(data, dict):
        return False
    return any(
        isinstance(v, dict) and ("script" in v or "trigger" in v)
        for k, v in data.items()
        if k not in _RESERVED
    )


def parse_ci(
    ctx: FileCtx, known_paths: set[str]
) -> tuple[CiConfig | None, list[Chunk], str | None]:
    """Parse one YAML file as CI configuration.

    Returns (None, [], reason) when the file is not CI or cannot be parsed, so the caller
    can fall back to generic chunks.
    """
    text = "\n".join(ctx.lines)
    loader = _CILoader(text)
    config = CiConfig()
    chunks: list[Chunk] = []
    jobs: dict[str, dict[str, Any]] = {}
    spans: dict[str, tuple[int, int]] = {}
    try:
        while loader.check_node():
            root = loader.get_node()
            if not isinstance(root, yaml.MappingNode):
                continue
            for key_node, value_node in root.value:
                if not isinstance(key_node, yaml.ScalarNode):
                    continue
                key = str(key_node.value)
                value = loader.construct_object(value_node, deep=True)
                if key == "stages" and isinstance(value, list):
                    config.stages = [str(s) for s in value if isinstance(s, str)]
                elif key == "include":
                    config.includes.extend(_includes(value, known_paths))
                elif key not in _RESERVED and isinstance(value, dict):
                    jobs[key] = value
                    spans[key] = _span(key_node, value_node)
    except yaml.YAMLError as exc:
        return None, [], f"yaml error: {str(exc).splitlines()[0] if str(exc) else 'invalid'}"
    finally:
        loader.dispose()

    if not jobs and not config.includes and not config.stages:
        return None, [], "no CI keys found"
    if not any("script" in j or "trigger" in j or "extends" in j for j in jobs.values()) and (
        not is_ci_path(ctx.path)
    ):
        return None, [], "yaml without CI jobs"

    for name, body in jobs.items():
        start, end = spans[name]
        config.jobs.append(_job(name, body, jobs, start, end))
        chunks.extend(ctx.chunks("ci_job", name, start, end, job=name))
    if config.includes or config.stages:
        # the file header (stages/includes/variables) is useful context on its own
        first_job = min((s for s, _ in spans.values()), default=len(ctx.lines) + 1)
        if first_job > 1:
            chunks.extend(ctx.chunks("ci_job", "(pipeline settings)", 1, first_job - 1))
    return config, chunks, None


def _span(key_node: yaml.Node, value_node: yaml.Node) -> tuple[int, int]:
    start = key_node.start_mark.line + 1
    end = value_node.end_mark.line + (1 if value_node.end_mark.column > 0 else 0)
    return start, max(end, start)


def _listify(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _flatten_text(value: Any) -> list[str]:
    out: list[str] = []
    for item in _listify(value):
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, list):
            out.extend(_flatten_text(item))
        elif isinstance(item, dict) and item.get("__tag__") == "reference":
            out.append(f"!reference {item.get('value')}")
        elif item is not None:
            out.append(str(item))
    return out


_SCRIPT_CLIP = 240


def _clip(line: str) -> str:
    """First line of a script entry, clipped. Full text stays in the job's chunk."""
    stripped = line.strip()
    first = stripped.splitlines()[0] if stripped else ""
    if len(first) > _SCRIPT_CLIP or len(stripped) > len(first):
        return first[: _SCRIPT_CLIP - 1] + "\u2026"
    return first


def _image(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("name"), str):
        return value["name"]
    return None


def _inherited(name: str, jobs: dict[str, dict[str, Any]], field: str, seen: set[str]) -> Any:
    """Value of `field` on the job or, failing that, on the jobs it extends."""
    if name in seen or name not in jobs:
        return None
    seen.add(name)
    body = jobs[name]
    if body.get(field) is not None:
        return body[field]
    for parent in _listify(body.get("extends")):
        if isinstance(parent, str):
            found = _inherited(parent, jobs, field, seen)
            if found is not None:
                return found
    return None


def _job(
    name: str, body: dict[str, Any], jobs: dict[str, dict[str, Any]], start: int, end: int
) -> CiJob:
    stage = _inherited(name, jobs, "stage", set())
    image = _image(_inherited(name, jobs, "image", set()))
    needs: list[str] = []
    for item in _listify(body.get("needs")):
        if isinstance(item, str):
            needs.append(item)
        elif (
            isinstance(item, dict) and isinstance(item.get("job"), str) and not item.get("project")
        ):
            needs.append(item["job"])
    trigger = body.get("trigger")
    trigger_include: list[str] = []
    if isinstance(trigger, dict):
        for inc in _listify(trigger.get("include")):
            if isinstance(inc, str):
                trigger_include.append(inc)
            elif isinstance(inc, dict):
                target = inc.get("local") or inc.get("artifact") or inc.get("template")
                if isinstance(target, str):
                    trigger_include.append(target)
    environment = body.get("environment")
    if isinstance(environment, dict):
        environment = environment.get("name")
    return CiJob(
        name=name,
        hidden=name.startswith("."),
        stage=str(stage)
        if stage is not None
        else (None if name.startswith(".") else _DEFAULT_STAGE),
        image=image,
        script=[_clip(line) for line in _flatten_text(body.get("script"))[:40]],
        needs=needs,
        extends=[e for e in _listify(body.get("extends")) if isinstance(e, str)],
        trigger_include=trigger_include,
        triggers=trigger is not None,
        rules_count=len(_listify(body.get("rules"))),
        environment=environment if isinstance(environment, str) else None,
        tags=[t for t in _listify(body.get("tags")) if isinstance(t, str)],
        start_line=start,
        end_line=end,
    )


def _includes(value: Any, known_paths: set[str]) -> list[CiInclude]:
    found: list[CiInclude] = []
    for item in _listify(value):
        if isinstance(item, str):
            kind = "remote" if item.startswith(("http://", "https://")) else "local"
            found.append(_make_include(kind, item, None, None, known_paths))
        elif isinstance(item, dict):
            if "local" in item:
                found.append(_make_include("local", str(item["local"]), None, None, known_paths))
            elif "template" in item:
                found.append(
                    _make_include("template", str(item["template"]), None, None, known_paths)
                )
            elif "remote" in item:
                found.append(_make_include("remote", str(item["remote"]), None, None, known_paths))
            elif "component" in item:
                found.append(
                    _make_include("component", str(item["component"]), None, None, known_paths)
                )
            elif "project" in item:
                for file in _listify(item.get("file")):
                    found.append(
                        _make_include(
                            "project",
                            str(file),
                            str(item["project"]),
                            str(item["ref"]) if item.get("ref") else None,
                            known_paths,
                        )
                    )
    return found


def _component_parts(target: str) -> tuple[str | None, str | None]:
    """`host/group/project/component@version` -> (`group/project`, `version`)."""
    path, _, version = target.partition("@")
    parts = path.split("/")
    if parts and ("." in parts[0] or parts[0].startswith("$")):
        parts = parts[1:]  # drop the host, e.g. gitlab.com or $CI_SERVER_FQDN
    project = "/".join(parts[:-1]) if len(parts) >= 2 else None
    return project, version or None


def _make_include(
    kind: str, target: str, project: str | None, ref: str | None, known_paths: set[str]
) -> CiInclude:
    if kind == "component":
        project, ref = _component_parts(target)
    resolved = None
    if kind == "local":
        candidate = target.lstrip("/")
        resolved = candidate if candidate in known_paths else None
    return CiInclude(kind=kind, target=target, project=project, ref=ref, resolved_path=resolved)
