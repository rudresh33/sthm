"""Study configuration loader, validator, thread limiter, and SHA-256 hasher."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

SUPPORTED_SCHEMA_VERSION = 1
MAX_N_JOBS = 2
VALID_STATUSES = frozenset({"draft", "frozen"})
FORBIDDEN_JIRA_FIELDS = frozenset({"watches", "votes", "updated", "resolutiondate", "subtasks"})
VALID_LINK_TYPES: tuple[str, ...] = ("subject_key", "body_key")

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_THREAD_ENV_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


@dataclass(frozen=True)
class JiraSourceConfig:
    """Validated configuration for the Apache JIRA REST API source."""

    base_url: str
    projects: tuple[str, ...]
    created_from: str
    created_to: str
    request_interval_s: float = 1.0
    user_agent: str = ""
    max_results: int = 100
    timeout_s: float = 30.0
    window_pad_days: int = 2


@dataclass(frozen=True)
class MailSourceConfig:
    """Validated configuration for the Apache Pony Mail source."""

    base_url: str = "https://lists.apache.org"
    lists: tuple[str, ...] = ()
    never_fetch_patterns: tuple[str, ...] = ("*-issues@*", "*-commits@*")
    drop_subject_prefixes: tuple[str, ...] = ("[jira]", "[GitHub]")
    bot_senders: tuple[str, ...] = (
        "Hadoop QA",
        "ASF GitHub Bot",
        "Apache Jenkins Server",
        "dependabot",
    )
    request_interval_s: float = 2.0
    user_agent: str = ""
    timeout_s: float = 60.0
    date_from: str | None = None
    date_to: str | None = None


@dataclass(frozen=True)
class LinkingConfig:
    """Validated configuration for email-to-ticket link filtering (Contingency C3)."""

    allowed_link_types: tuple[str, ...] = VALID_LINK_TYPES


@dataclass(frozen=True)
class StudyConfig:
    """Validated study configuration and its deterministic SHA-256 digest."""

    schema_version: int
    status: str
    study_id: str
    snapshot_utc: str
    seed: int
    n_jobs: int
    jira: JiraSourceConfig
    raw: dict[str, Any]
    config_sha256: str
    source_path: Path | None = None
    mail: MailSourceConfig | None = None
    linking: LinkingConfig = LinkingConfig()


def configure_thread_limits(n_jobs: int = 2) -> None:
    """Validate and enforce thread environment limits (1 <= n_jobs <= 2)."""
    if not isinstance(n_jobs, int) or isinstance(n_jobs, bool):
        raise ValueError(f"n_jobs must be an int, got {type(n_jobs).__name__}")
    if not (1 <= n_jobs <= MAX_N_JOBS):
        raise ValueError(f"n_jobs must satisfy 1 <= n_jobs <= {MAX_N_JOBS}, got {n_jobs}")
    value = str(n_jobs)
    for var in _THREAD_ENV_VARS:
        os.environ[var] = value


def _normalize_for_hash(value: Any) -> Any:
    """Recursively normalize YAML-loaded objects into deterministic JSON-safe values."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _normalize_for_hash(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_for_hash(item) for item in value]
    return value


def compute_config_sha256(raw_config: Mapping[str, Any]) -> str:
    """Compute deterministic lowercase hex SHA-256 over canonicalized config JSON."""
    normalized = _normalize_for_hash(raw_config)
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_int(value: Any, field_name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer")
    return value


def _require_number(value: Any, field_name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{field_name} must be a number")
    return float(value)


def _parse_iso_date(value: Any, field_name: str) -> str:
    if isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a YYYY-MM-DD date, got datetime")
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a YYYY-MM-DD date string")
    text = value.strip()
    if not _ISO_DATE_RE.match(text):
        raise ValueError(f"{field_name} must match YYYY-MM-DD, got {value!r}")
    date.fromisoformat(text)
    return text


def _parse_snapshot_utc(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value
        raw_str = value.isoformat()
    elif isinstance(value, str) and value.strip():
        raw_str = value.strip()
        iso_text = raw_str[:-1] + "+00:00" if raw_str.endswith("Z") else raw_str
        try:
            dt = datetime.fromisoformat(iso_text)
        except ValueError as exc:
            raise ValueError(f"snapshot_utc is not valid ISO-8601: {value!r}") from exc
    else:
        raise ValueError("snapshot_utc must be a timezone-aware ISO-8601 timestamp")
    if dt.tzinfo is None:
        raise ValueError("snapshot_utc must include timezone offset or trailing 'Z'")
    return raw_str


def _validate_features_block(features: Any) -> None:
    if not isinstance(features, Mapping):
        raise ValueError("features must be a mapping")
    if features.get("default") != "deny":
        raise ValueError("features.default must be 'deny'")
    for list_key in ("model_A_communication", "model_B_structural"):
        items = features.get(list_key)
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError(f"features.{list_key} must be a list")
        for field in items:
            if not isinstance(field, str) or not field.strip():
                raise ValueError(f"features.{list_key} entries must be non-empty strings")
            name = field.strip()
            if name in FORBIDDEN_JIRA_FIELDS or name.startswith("customfield_"):
                raise ValueError(f"features.{list_key} contains forbidden field {name!r}")


def _validate_jira_block(jira_raw: Any, top_level_ua: Any) -> JiraSourceConfig:
    if not isinstance(jira_raw, Mapping):
        raise ValueError("sources.jira must be a mapping")

    base_url_raw = _require_non_empty_str(jira_raw.get("base_url"), "sources.jira.base_url")
    if not (base_url_raw.startswith("http://") or base_url_raw.startswith("https://")):
        raise ValueError("sources.jira.base_url must start with http:// or https://")
    base_url = base_url_raw.rstrip("/")

    projects_raw = jira_raw.get("projects")
    if not isinstance(projects_raw, list) or not projects_raw:
        raise ValueError("sources.jira.projects must be a non-empty list")
    seen_projects: set[str] = set()
    projects: list[str] = []
    for item in projects_raw:
        proj = _require_non_empty_str(item, "sources.jira.projects[]")
        if proj in seen_projects:
            raise ValueError(f"sources.jira.projects contains duplicate project {proj!r}")
        seen_projects.add(proj)
        projects.append(proj)

    created_from = _parse_iso_date(jira_raw.get("created_from"), "sources.jira.created_from")
    created_to = _parse_iso_date(jira_raw.get("created_to"), "sources.jira.created_to")
    if date.fromisoformat(created_from) > date.fromisoformat(created_to):
        raise ValueError("sources.jira.created_from must be <= sources.jira.created_to")

    interval = _require_number(
        jira_raw.get("request_interval_s", 1.0),
        "sources.jira.request_interval_s",
    )
    if interval < 0.0:
        raise ValueError("sources.jira.request_interval_s must be >= 0.0")

    ua_raw = jira_raw.get("user_agent", top_level_ua)
    user_agent = _require_non_empty_str(ua_raw, "sources.jira.user_agent")

    max_results = _require_int(jira_raw.get("max_results", 100), "sources.jira.max_results")
    if not (1 <= max_results <= 1000):
        raise ValueError("sources.jira.max_results must be between 1 and 1000")

    timeout_s = _require_number(jira_raw.get("timeout_s", 30.0), "sources.jira.timeout_s")
    if timeout_s <= 0.0:
        raise ValueError("sources.jira.timeout_s must be > 0.0")

    window_pad_days = _require_int(
        jira_raw.get("window_pad_days", 2),
        "sources.jira.window_pad_days",
    )
    if window_pad_days < 0:
        raise ValueError("sources.jira.window_pad_days must be >= 0")

    return JiraSourceConfig(
        base_url=base_url,
        projects=tuple(projects),
        created_from=created_from,
        created_to=created_to,
        request_interval_s=interval,
        user_agent=user_agent,
        max_results=max_results,
        timeout_s=timeout_s,
        window_pad_days=window_pad_days,
    )


def _require_str_tuple(
    value: Any,
    field_name: str,
    *,
    default: tuple[str, ...],
) -> tuple[str, ...]:
    if value is None:
        return default
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list")
    return tuple(_require_non_empty_str(item, f"{field_name}[]") for item in value)


def _validate_mail_block(
    mail_raw: Any,
    top_level_ua: Any,
    jira_cfg: JiraSourceConfig,
) -> MailSourceConfig:
    if not isinstance(mail_raw, Mapping):
        raise ValueError("sources.mail must be a mapping")

    base_url_raw = _require_non_empty_str(
        mail_raw.get("base_url", "https://lists.apache.org"),
        "sources.mail.base_url",
    )
    if not (base_url_raw.startswith("http://") or base_url_raw.startswith("https://")):
        raise ValueError("sources.mail.base_url must start with http:// or https://")
    base_url = base_url_raw.rstrip("/")

    lists_raw = mail_raw.get("lists")
    if not isinstance(lists_raw, list) or not lists_raw:
        raise ValueError("sources.mail.lists must be a non-empty list")
    seen_lists: set[str] = set()
    lists: list[str] = []
    for item in lists_raw:
        addr = _require_non_empty_str(item, "sources.mail.lists[]")
        if addr.count("@") != 1:
            raise ValueError(f"sources.mail.lists[] must be local@domain, got {addr!r}")
        local, domain = addr.split("@", 1)
        if not local or not domain:
            raise ValueError(f"sources.mail.lists[] must have non-empty local and domain: {addr!r}")
        key = addr.casefold()
        if key in seen_lists:
            raise ValueError(f"sources.mail.lists contains duplicate list {addr!r}")
        seen_lists.add(key)
        lists.append(addr)

    never_fetch_patterns = _require_str_tuple(
        mail_raw.get("never_fetch_patterns"),
        "sources.mail.never_fetch_patterns",
        default=("*-issues@*", "*-commits@*"),
    )
    drop_subject_prefixes = _require_str_tuple(
        mail_raw.get("drop_subject_prefixes"),
        "sources.mail.drop_subject_prefixes",
        default=("[jira]", "[GitHub]"),
    )
    bot_senders = _require_str_tuple(
        mail_raw.get("bot_senders"),
        "sources.mail.bot_senders",
        default=("Hadoop QA", "ASF GitHub Bot", "Apache Jenkins Server", "dependabot"),
    )

    interval = _require_number(
        mail_raw.get("request_interval_s", 2.0),
        "sources.mail.request_interval_s",
    )
    if interval < 0.0:
        raise ValueError("sources.mail.request_interval_s must be >= 0.0")

    ua_raw = mail_raw.get("user_agent")
    if ua_raw is None:
        ua_raw = top_level_ua if top_level_ua is not None else jira_cfg.user_agent
    user_agent = _require_non_empty_str(ua_raw, "sources.mail.user_agent")

    timeout_s = _require_number(mail_raw.get("timeout_s", 60.0), "sources.mail.timeout_s")
    if timeout_s <= 0.0:
        raise ValueError("sources.mail.timeout_s must be > 0.0")

    date_from_raw = mail_raw.get("date_from")
    date_to_raw = mail_raw.get("date_to")
    date_from = (
        _parse_iso_date(date_from_raw, "sources.mail.date_from")
        if date_from_raw is not None
        else jira_cfg.created_from
    )
    date_to = (
        _parse_iso_date(date_to_raw, "sources.mail.date_to")
        if date_to_raw is not None
        else jira_cfg.created_to
    )
    if date.fromisoformat(date_from) > date.fromisoformat(date_to):
        raise ValueError("sources.mail.date_from must be <= sources.mail.date_to")

    return MailSourceConfig(
        base_url=base_url,
        lists=tuple(lists),
        never_fetch_patterns=never_fetch_patterns,
        drop_subject_prefixes=drop_subject_prefixes,
        bot_senders=bot_senders,
        request_interval_s=interval,
        user_agent=user_agent,
        timeout_s=timeout_s,
        date_from=date_from,
        date_to=date_to,
    )


def _validate_linking_block(raw_linking: Any) -> LinkingConfig:
    if raw_linking is None:
        return LinkingConfig()
    if not isinstance(raw_linking, Mapping):
        raise ValueError("linking must be a mapping")
    allowed_raw = raw_linking.get("allowed_link_types")
    if allowed_raw is None:
        return LinkingConfig()
    if not isinstance(allowed_raw, (list, tuple)) or not allowed_raw:
        raise ValueError("linking.allowed_link_types must be a non-empty list")
    valid_set = frozenset(VALID_LINK_TYPES)
    unique_types: list[str] = []
    seen: set[str] = set()
    for item in allowed_raw:
        token = _require_non_empty_str(item, "linking.allowed_link_types[]")
        if token not in valid_set:
            raise ValueError(
                f"linking.allowed_link_types contains unsupported link type {token!r}; "
                f"allowed: {list(VALID_LINK_TYPES)}"
            )
        if token not in seen:
            seen.add(token)
            unique_types.append(token)
    return LinkingConfig(allowed_link_types=tuple(unique_types))


def validate_config(data: Any, *, source_path: Path | None = None) -> StudyConfig:
    """Validate raw parsed YAML dictionary and return an immutable StudyConfig."""
    if not isinstance(data, dict):
        raise ValueError("Study config root must be a YAML mapping")

    schema_version = _require_int(data.get("schema_version"), "schema_version")
    if schema_version != SUPPORTED_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported schema_version {schema_version}; expected {SUPPORTED_SCHEMA_VERSION}"
        )

    status = _require_non_empty_str(data.get("status"), "status")
    if status not in VALID_STATUSES:
        raise ValueError(f"status must be one of {sorted(VALID_STATUSES)}, got {status!r}")

    study_id = _require_non_empty_str(data.get("study_id"), "study_id")
    snapshot_utc = _parse_snapshot_utc(data.get("snapshot_utc"))
    seed = _require_int(data.get("seed"), "seed")

    n_jobs = _require_int(data.get("n_jobs", MAX_N_JOBS), "n_jobs")
    if not (1 <= n_jobs <= MAX_N_JOBS):
        raise ValueError(f"n_jobs must satisfy 1 <= n_jobs <= {MAX_N_JOBS}, got {n_jobs}")

    sources = data.get("sources")
    if not isinstance(sources, Mapping):
        raise ValueError("sources must be a mapping")
    jira_cfg = _validate_jira_block(sources.get("jira"), data.get("user_agent"))
    mail_cfg = (
        _validate_mail_block(sources.get("mail"), data.get("user_agent"), jira_cfg)
        if sources.get("mail") is not None
        else None
    )

    if "features" in data:
        _validate_features_block(data["features"])
    linking_cfg = _validate_linking_block(data.get("linking"))

    config_sha256 = compute_config_sha256(data)
    return StudyConfig(
        schema_version=schema_version,
        status=status,
        study_id=study_id,
        snapshot_utc=snapshot_utc,
        seed=seed,
        n_jobs=n_jobs,
        jira=jira_cfg,
        mail=mail_cfg,
        raw=dict(data),
        config_sha256=config_sha256,
        source_path=source_path,
        linking=linking_cfg,
    )


def load_config(path: Path | str) -> StudyConfig:
    """Load a study YAML file, validate schema, enforce thread limits, and return StudyConfig."""
    config_path = Path(path)
    text = config_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(text)
    cfg = validate_config(parsed, source_path=config_path)
    configure_thread_limits(cfg.n_jobs)
    return cfg
