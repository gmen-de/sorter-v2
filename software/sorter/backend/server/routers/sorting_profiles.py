"""Local machine endpoints for Hive-backed sorting profiles."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from bin_contents import start_new_sorting_session
from bin_layout_store import get_exit_bin
from local_state import get_hive_config, get_sorting_profile_sync_state, set_sorting_profile_sync_state
from server import shared_state
from server.hive_models import HiveClient, HiveError
from hive_profile_writer import HiveProfileError, createProfile, profileNames, writeTarget
from resort_profile import (
    MIN_PIECES,
    binLabel,
    boxMaxDimensionMm,
    boxVolumeMm3,
    buildHiveDocument,
    estimateBoxMm3,
    estimateMaxDimensionMm,
    groupByShape,
    groupPlacements,
    isLarge,
    nextRunName,
    parseTimestamp,
    planPlacement,
    smallBinLimitMm,
)
from sorting_profile import profileSummary
from server.routers.bins import (
    assign_categories_to_bins,
    bin_slots,
    clear_bin_category_assignments,
    _current_bin_categories,
    _apply_and_persist_bin_categories,
)

router = APIRouter()


class ApplySortingProfilePayload(BaseModel):
    target_id: str
    profile_id: str
    profile_name: str
    version_id: str
    version_number: int | None = None
    version_label: str | None = None
    # Legacy flag; still supported. ``preassign_mode`` is the new name and
    # carries richer semantics ("empty" vs. "rules").
    reset_bin_categories: bool = False
    # "empty"  → clear all bin category assignments (dynamic assignment).
    # "rules"  → walk the profile's rules in order and seed bin i with
    #            rule i's id.
    # ``None`` → do nothing to bin assignments.
    preassign_mode: str | None = None


def _load_targets() -> list[dict[str, Any]]:
    config = get_hive_config() or {}
    targets = config.get("targets")
    if not isinstance(targets, list):
        return []
    return [target for target in targets if isinstance(target, dict)]


def _get_target_or_404(target_id: str) -> dict[str, Any]:
    for target in _load_targets():
        if target.get("id") == target_id:
            return target
    raise HTTPException(status_code=404, detail="Hive target not found.")


def _target_client(target: dict[str, Any]) -> HiveClient:
    url = target.get("url")
    api_token = target.get("api_token")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(status_code=400, detail="Hive target URL is missing.")
    if not isinstance(api_token, str) or not api_token.strip():
        raise HTTPException(status_code=400, detail="Hive target token is missing.")
    return HiveClient(url.strip(), api_token.strip())


def _hive_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HiveError):
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    return HTTPException(status_code=502, detail=f"Hive could not be reached: {exc}")


def _target_meta(target: dict[str, Any]) -> dict[str, Any]:
    # Metadata only — no network. Shaped like a full library entry with empty
    # profiles so the UI can render target cards/skeletons before the Hive
    # fetch lands.
    return {
        "id": target.get("id"),
        "name": target.get("name") or target.get("url"),
        "url": target.get("url"),
        "enabled": bool(target.get("enabled", False)),
        "machine_id": target.get("machine_id"),
        "profiles": [],
        "assignment": None,
        "error": None,
    }


def _fetch_target_library(target: dict[str, Any]) -> dict[str, Any]:
    payload = _target_meta(target)
    if not payload["enabled"]:
        return payload
    try:
        body = _target_client(target).profile_library()
        payload["profiles"] = body.get("profiles", []) if isinstance(body, dict) else []
        payload["assignment"] = body.get("assignment") if isinstance(body, dict) else None
    except Exception as exc:
        payload["error"] = exc.detail if isinstance(exc, HTTPException) else str(exc)
    return payload


def _preassign_bins_from_rules(artifact: dict[str, Any]) -> int:
    """Seed bin category assignments from the artifact's rule order.

    Walks top-level non-disabled rules in order; each rule's id gets
    written to the next available bin (layer → section → bin). Rules
    keep their ordering from the artifact so the operator can plan
    physical placement ahead of time. Returns the number of bins that
    received an assignment.
    """
    rules = artifact.get("rules") if isinstance(artifact, dict) else None
    if not isinstance(rules, list):
        return 0
    rule_ids: list[str] = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        if rule.get("disabled"):
            continue
        rid = rule.get("id")
        if isinstance(rid, str) and rid:
            rule_ids.append(rid)
    if not rule_ids:
        return 0

    exit_cfg = get_exit_bin()
    exit_key = (
        (exit_cfg["layer_index"], exit_cfg["section_index"], exit_cfg["bin_index"])
        if isinstance(exit_cfg, dict)
        else None
    )

    categories = _current_bin_categories()
    assigned = 0
    for layer_idx, layer in enumerate(categories):
        for section_idx, section in enumerate(layer):
            for bin_idx, bin_categories in enumerate(section):
                # The exit bin is the discard: it is never given a category,
                # by this or any other assignment path (see assignable_bins).
                if (layer_idx, section_idx, bin_idx) == exit_key:
                    continue
                if assigned >= len(rule_ids):
                    continue
                bin_categories.clear()
                bin_categories.append(rule_ids[assigned])
                assigned += 1
    # No MISC auto-reservation here — unmatched pieces fall through to the
    # bottom tray via distribution's passthrough branch, which the UI now
    # renders as a virtual bin. Reserving a real bin for MISC wastes a
    # physical slot.
    if assigned > 0:
        _apply_and_persist_bin_categories(categories)
    return assigned


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    target_path = Path(path).expanduser().resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target_path.parent, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# ─── Local (on-disk) sorting profiles ──────────────────────────────────────
# A properly-named library of saved profiles sitting next to local_state.sqlite.
# Each is a standard artifact JSON (same shape Hive emits). Writes are atomic
# (temp + fsync + rename) and reads open-and-close — nothing is held open, so a
# crash or OS hiccup can't leave a half-written or locked profile behind.


def _local_profiles_dir() -> Path:
    if shared_state.gc_ref is not None and getattr(shared_state.gc_ref, "local_profiles_dir", None):
        directory = Path(shared_state.gc_ref.local_profiles_dir)
    else:
        directory = Path(__file__).resolve().parents[2] / "sorting_profiles"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _safe_local_path(filename: str) -> Path:
    name = os.path.basename((filename or "").strip())
    if not name or name.startswith(".") or not name.endswith(".json"):
        raise HTTPException(status_code=400, detail="Invalid profile filename.")
    directory = _local_profiles_dir()
    resolved = (directory / name).resolve()
    if resolved.parent != directory.resolve():
        raise HTTPException(status_code=400, detail="Invalid profile filename.")
    return resolved


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug or "profile"


def _unique_local_path(base: str) -> Path:
    directory = _local_profiles_dir()
    stem = _slugify(base)
    candidate = directory / f"{stem}.json"
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{counter}.json"
        counter += 1
    return candidate


def _profile_file_meta(path: Path) -> dict[str, Any]:
    data = profileSummary(path)
    return {
        "name": data.get("name"),
        "description": data.get("description"),
        "profile_type": data.get("profile_type"),
        "default_category_id": data.get("default_category_id"),
        "artifact_hash": data.get("artifact_hash"),
        "updated_at": data.get("updated_at"),
        "rule_count": len(data.get("rules", []) or []),
        "category_count": len(data.get("categories", {}) or {}),
        "part_count": data["part_count"],
    }


def _mtime_iso(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    except OSError:
        return None


def _local_profile_entry_light(path: Path, active_filename: str | None) -> dict[str, Any]:
    # No parse — filename/stem/mtime only. Counts and the real name are filled
    # in lazily by GET /local/{filename}/meta so first paint never touches the
    # multi-MB file.
    return {
        "filename": path.name,
        "id": path.stem,
        "name": None,
        "description": None,
        "profile_type": None,
        "rule_count": None,
        "category_count": None,
        "part_count": None,
        "artifact_hash": None,
        "updated_at": _mtime_iso(path),
        "is_active": bool(active_filename and path.name == active_filename),
        "error": None,
    }


def _local_profile_entry(
    path: Path, active_hash: str | None, active_filename: str | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "filename": path.name,
        "id": path.stem,
        "name": None,
        "description": None,
        "profile_type": None,
        "rule_count": None,
        "category_count": None,
        "part_count": None,
        "artifact_hash": None,
        "updated_at": None,
        "is_active": False,
        "error": None,
    }
    try:
        meta = _profile_file_meta(path)
    except Exception as exc:
        entry["error"] = str(exc)
        return entry
    artifact_hash = meta["artifact_hash"]
    entry.update(
        {
            "name": meta["name"] or path.stem,
            "description": meta["description"],
            "profile_type": meta["profile_type"],
            "rule_count": meta["rule_count"],
            "category_count": meta["category_count"],
            "part_count": meta["part_count"],
            "artifact_hash": artifact_hash,
        }
    )
    entry["updated_at"] = _mtime_iso(path)
    if active_filename and path.name == active_filename:
        entry["is_active"] = True
    elif artifact_hash and active_hash and artifact_hash == active_hash:
        entry["is_active"] = True
    return entry


def _list_local_profiles() -> list[dict[str, Any]]:
    sync_state = get_sorting_profile_sync_state() or {}
    active_filename = (
        sync_state.get("local_filename") if sync_state.get("source") == "local" else None
    )
    active_hash = sync_state.get("artifact_hash")
    return [
        _local_profile_entry(path, active_hash, active_filename)
        for path in sorted(_local_profiles_dir().glob("*.json"))
    ]


def _active_profile_path() -> str | None:
    return shared_state.gc_ref.sorting_profile_path if shared_state.gc_ref is not None else None


def _current_local_profile_status() -> dict[str, Any]:
    sync_state = get_sorting_profile_sync_state() or {}
    path = _active_profile_path()
    metadata: dict[str, Any] = {}
    if path and os.path.exists(path):
        try:
            meta = _profile_file_meta(Path(path))
            metadata = {
                "path": path,
                "name": meta["name"],
                "description": meta["description"],
                "artifact_hash": meta["artifact_hash"],
                "default_category_id": meta["default_category_id"],
                "category_count": meta["category_count"],
                "rule_count": meta["rule_count"],
                "updated_at": meta["updated_at"],
            }
        except Exception as exc:
            metadata = {"path": path, "error": str(exc)}
    return {
        "sync_state": sync_state,
        "local_profile": metadata,
    }


def _current_local_profile_status_light() -> dict[str, Any]:
    # No parse: name comes from sync_state; counts are omitted (the /profiles
    # page only needs the active name here, and even that is a rare fallback).
    sync_state = get_sorting_profile_sync_state() or {}
    path = _active_profile_path()
    metadata: dict[str, Any] = {}
    if path and os.path.exists(path):
        metadata = {
            "path": path,
            "name": sync_state.get("profile_name"),
            "artifact_hash": sync_state.get("artifact_hash"),
            "updated_at": _mtime_iso(Path(path)),
        }
    return {
        "sync_state": sync_state,
        "local_profile": metadata,
    }


def _list_local_profiles_light() -> list[dict[str, Any]]:
    sync_state = get_sorting_profile_sync_state() or {}
    active_filename = (
        sync_state.get("local_filename") if sync_state.get("source") == "local" else None
    )
    return [
        _local_profile_entry_light(path, active_filename)
        for path in sorted(_local_profiles_dir().glob("*.json"))
    ]


def _reload_runtime_profile() -> bool:
    controller = shared_state.controller_ref
    if controller is None or not hasattr(controller, "reloadSortingProfile"):
        return False
    controller.reloadSortingProfile()
    try:
        from server.set_progress_sync import getSetProgressSyncWorker

        getSetProgressSyncWorker().notify()
    except Exception:
        pass
    return True


@router.get("/api/sorting-profiles/library")
def get_sorting_profile_library() -> dict[str, Any]:
    # Bundled view (local + every target's Hive fetch, sequentially). Kept for
    # the sorting-profile dropdown. The /profiles page uses the split
    # /local + /targets/{id}/library endpoints so fast local data renders
    # before the slow per-target Hive calls resolve.
    return {
        "targets": [_fetch_target_library(target) for target in _load_targets()],
        "local_profiles": _list_local_profiles(),
        **_current_local_profile_status(),
    }


@router.get("/api/sorting-profiles/local")
def get_sorting_profile_local() -> dict[str, Any]:
    # Fast tier: target metadata, active sync state, and local-profile
    # filenames. No Hive network AND no multi-MB JSON parse — counts/names for
    # local profiles are filled in lazily via /local/{filename}/meta so this
    # returns in milliseconds and the page can skeleton everything at once.
    return {
        "targets": [_target_meta(target) for target in _load_targets()],
        "local_profiles": _list_local_profiles_light(),
        **_current_local_profile_status_light(),
    }


@router.get("/api/sorting-profiles/local/{filename}/meta")
def get_local_profile_meta(filename: str) -> dict[str, Any]:
    # Lazy per-card metadata (name, counts) for a local profile. Parses the file
    # once and caches by mtime, so the 10s poll and re-renders are free.
    path = _safe_local_path(filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Local profile not found.")
    try:
        meta = _profile_file_meta(path)
    except Exception as exc:
        return {"filename": path.name, "error": str(exc)}
    return {
        "filename": path.name,
        "name": meta["name"] or path.stem,
        "description": meta["description"],
        "profile_type": meta["profile_type"],
        "rule_count": meta["rule_count"],
        "category_count": meta["category_count"],
        "part_count": meta["part_count"],
        "artifact_hash": meta["artifact_hash"],
    }


@router.get("/api/sorting-profiles/targets/{target_id}/library")
def get_sorting_profile_target_library(target_id: str) -> dict[str, Any]:
    # Single target's Hive fetch. The page calls one of these per enabled
    # target in parallel so a slow/erroring target doesn't block the others.
    return _fetch_target_library(_get_target_or_404(target_id))


@router.get("/api/sorting-profiles/targets/{target_id}/profiles/{profile_id}")
def get_sorting_profile_detail(
    target_id: str,
    profile_id: str,
    version_id: str | None = None,
) -> dict[str, Any]:
    client = _target_client(_get_target_or_404(target_id))
    try:
        data = client.profile_detail(profile_id, version_id)
    except Exception as exc:
        raise _hive_http_error(exc) from exc
    return data if isinstance(data, dict) else {"data": data}


@router.get("/api/sorting-profiles/route")
def route_piece(part_id: str, color_id: str | None = None) -> dict[str, Any]:
    """Where a piece would go under the profile this machine runs now, kit
    counts included: its bin's category and name. Nothing moves."""
    controller = shared_state.controller_ref
    profile = getattr(getattr(controller, "coordinator", None), "sorting_profile", None)
    path = _active_profile_path()
    if profile is None:
        if not path or not os.path.exists(path):
            raise HTTPException(status_code=404, detail="No sorting profile is active.")
        from sorting_profile import JsonSortingProfile

        profile = JsonSortingProfile(shared_state.gc_ref)
    category_id = profile.getCategoryIdForPart(part_id.strip(), (color_id or "").strip() or "any_color")
    categories: dict[str, Any] = {}
    if path and os.path.exists(path):
        try:
            categories = profileSummary(path).get("categories") or {}
        except (OSError, ValueError):
            categories = {}
    meta = categories.get(category_id) if isinstance(categories.get(category_id), dict) else {}
    return {
        "part_id": part_id,
        "color_id": color_id,
        "category_id": category_id,
        "category_name": meta.get("name") or category_id,
        "bin": meta,
    }


@router.post("/api/sorting-profiles/reload")
def reload_sorting_profile() -> dict[str, Any]:
    return {
        "ok": True,
        "reloaded": _reload_runtime_profile(),
        **_current_local_profile_status(),
    }


@router.post("/api/sorting-profiles/apply")
def apply_sorting_profile(payload: ApplySortingProfilePayload) -> dict[str, Any]:
    target = _get_target_or_404(payload.target_id)
    client = _target_client(target)

    if shared_state.gc_ref is None:
        raise HTTPException(status_code=500, detail="Global config not initialized.")

    # Normalize mode: legacy ``reset_bin_categories`` maps to "empty".
    mode = payload.preassign_mode
    if mode is None and payload.reset_bin_categories:
        mode = "empty"

    reset_result: dict[str, Any] | None = None
    if mode in ("empty", "rules"):
        reset_result = clear_bin_category_assignments(scope="all")

    try:
        client.assign_profile(payload.profile_id, payload.version_id)
        artifact = client.profile_artifact(payload.version_id)
    except Exception as exc:
        raise _hive_http_error(exc) from exc

    artifact_hash = str(artifact.get("artifact_hash") or "")
    _atomic_write_json(shared_state.gc_ref.sorting_profile_path, artifact)
    reloaded = _reload_runtime_profile()

    preassigned_count = 0
    if mode == "rules":
        preassigned_count = _preassign_bins_from_rules(artifact)

    sync_state = {
        "source": "hive",
        "local_filename": None,
        "target_id": payload.target_id,
        "target_name": target.get("name") or target.get("url"),
        "target_url": client.api_url,
        "profile_id": payload.profile_id,
        "profile_name": payload.profile_name,
        "version_id": payload.version_id,
        "version_number": payload.version_number,
        "version_label": payload.version_label,
        "artifact_hash": artifact_hash or None,
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "last_error": None,
    }

    activation_error: str | None = None
    try:
        activation_data = client.report_profile_activation(payload.version_id, artifact_hash or None)
        if isinstance(activation_data, dict):
            sync_state["activated_at"] = datetime.now(timezone.utc).isoformat()
            sync_state["assignment"] = activation_data
    except Exception as exc:
        activation_error = str(exc)

    if activation_error:
        sync_state["last_error"] = activation_error

    set_sorting_profile_sync_state(sync_state)
    start_new_sorting_session(reason="profile_activated")
    try:
        from server.set_progress_sync import getSetProgressSyncWorker

        getSetProgressSyncWorker().notify()
    except Exception:
        pass

    status = _current_local_profile_status()
    shared_state.publishSortingProfileStatus(status)
    return {
        "ok": True,
        "reloaded": reloaded,
        "bin_categories_reset": bool(reset_result),
        "bin_categories_reset_message": reset_result.get("message") if isinstance(reset_result, dict) else None,
        "preassigned_count": preassigned_count,
        "activation_error": activation_error,
        **status,
    }


def apply_first_default_profile_if_none() -> dict[str, Any] | None:
    """A sorter with no profile yet starts on its Hive's first default
    profile (BrickLink categories), so it sorts sensibly as soon as it is set
    up. Does nothing when a profile is active, or no Hive has defaults."""
    gc = shared_state.gc_ref
    if gc is None or os.path.exists(gc.sorting_profile_path):
        return None
    for target in _load_targets():
        if not target.get("enabled"):
            continue
        library = _fetch_target_library(target)
        defaults = sorted(
            (
                profile
                for profile in library.get("profiles") or []
                if isinstance(profile, dict)
                and profile.get("is_default")
                and isinstance(profile.get("latest_published_version"), dict)
            ),
            key=lambda profile: profile.get("default_rank") or 1_000_000,
        )
        if not defaults:
            continue
        profile = defaults[0]
        version = profile["latest_published_version"]
        gc.logger.info(f"Sorting profile: none active; starting on {profile.get('name')!r} from {target.get('name')}")
        return apply_sorting_profile(
            ApplySortingProfilePayload(
                target_id=str(target["id"]),
                profile_id=str(profile["id"]),
                profile_name=str(profile.get("name") or "Default"),
                version_id=str(version["id"]),
                version_number=version.get("version_number"),
                version_label=version.get("label"),
            )
        )
    return None


def start_first_default_profile_if_none() -> None:
    """The same, off the request path (it downloads from Hive)."""
    import threading

    def run() -> None:
        try:
            apply_first_default_profile_if_none()
        except Exception as exc:
            if shared_state.gc_ref is not None:
                shared_state.gc_ref.logger.warning(f"Sorting profile: could not start on a default: {exc}")

    threading.Thread(target=run, name="default-profile", daemon=True).start()


class ApplyLocalSortingProfilePayload(BaseModel):
    filename: str
    reset_bin_categories: bool = False
    preassign_mode: str | None = None


class UploadLocalSortingProfilePayload(BaseModel):
    artifact: dict[str, Any]
    name: str | None = None


def _is_profile_artifact(artifact: Any) -> bool:
    return isinstance(artifact, dict) and (
        isinstance(artifact.get("program"), dict) or "part_to_category" in artifact
    )


def _load_local_artifact(path: Path) -> dict[str, Any]:
    try:
        with open(path, "r") as handle:
            artifact = json.load(handle)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Profile file is corrupt: {exc}")
    if not _is_profile_artifact(artifact):
        raise HTTPException(
            status_code=400,
            detail="Profile is not a valid sorting profile (it has neither a program nor a part map).",
        )
    return artifact


@router.post("/api/sorting-profiles/local/apply")
def apply_local_sorting_profile(payload: ApplyLocalSortingProfilePayload) -> dict[str, Any]:
    if shared_state.gc_ref is None:
        raise HTTPException(status_code=500, detail="Global config not initialized.")

    path = _safe_local_path(payload.filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Local profile not found.")
    artifact = _load_local_artifact(path)

    mode = payload.preassign_mode
    if mode is None and payload.reset_bin_categories:
        mode = "empty"
    reset_result: dict[str, Any] | None = None
    if mode in ("empty", "rules"):
        reset_result = clear_bin_category_assignments(scope="all")

    _atomic_write_json(shared_state.gc_ref.sorting_profile_path, artifact)
    reloaded = _reload_runtime_profile()

    preassigned_count = 0
    if mode == "rules":
        preassigned_count = _preassign_bins_from_rules(artifact)

    name = str(artifact.get("name") or path.stem)
    now = datetime.now(timezone.utc).isoformat()
    sync_state = {
        "source": "local",
        "local_filename": path.name,
        "target_id": None,
        "target_name": "Local",
        "target_url": None,
        "profile_id": None,
        "profile_name": name,
        "version_id": None,
        "version_number": None,
        "version_label": None,
        "artifact_hash": str(artifact.get("artifact_hash") or "") or None,
        "applied_at": now,
        "activated_at": now,
        "last_error": None,
    }
    set_sorting_profile_sync_state(sync_state)
    start_new_sorting_session(reason="profile_activated")
    try:
        from server.set_progress_sync import getSetProgressSyncWorker

        getSetProgressSyncWorker().notify()
    except Exception:
        pass

    status = _current_local_profile_status()
    shared_state.publishSortingProfileStatus(status)
    return {
        "ok": True,
        "reloaded": reloaded,
        "bin_categories_reset": bool(reset_result),
        "bin_categories_reset_message": reset_result.get("message") if isinstance(reset_result, dict) else None,
        "preassigned_count": preassigned_count,
        "local_profiles": _list_local_profiles(),
        **status,
    }


@router.post("/api/sorting-profiles/local/upload")
def upload_local_sorting_profile(payload: UploadLocalSortingProfilePayload) -> dict[str, Any]:
    artifact = payload.artifact
    if not _is_profile_artifact(artifact):
        raise HTTPException(
            status_code=400,
            detail="Uploaded JSON is not a valid sorting profile (it has neither a program nor a part map).",
        )
    name = (payload.name or "").strip()
    if name:
        artifact = {**artifact, "name": name}
    base = name or str(artifact.get("name") or artifact.get("id") or "profile")
    dest = _unique_local_path(base)
    _atomic_write_json(str(dest), artifact)
    return {
        "ok": True,
        "profile": _local_profile_entry(dest, None, None),
        "local_profiles": _list_local_profiles(),
    }


AUTO_PROFILE_FILENAME = "auto-by-shape.json"
AUTO_PROFILE_ARTIFACT: dict[str, Any] = {
    "name": "Auto by shape",
    "description": (
        "Every part shape, in any colour and mold version, gets its own bin: the first piece of a shape "
        "takes the next free bin that fits it, later ones of that shape go to the same bin, and what finds "
        "no free bin goes to the exit bin."
    ),
    "program": {"rules": [], "fallback": {"by": "shape"}, "default": "misc"},
}


@router.post("/api/sorting-profiles/auto")
def activate_auto_profile() -> dict[str, Any]:
    """Put the auto profile (one bin per part shape, handed out as shapes
    arrive) in place and empty the bins' assignments."""
    path = _safe_local_path(AUTO_PROFILE_FILENAME)
    _atomic_write_json(str(path), AUTO_PROFILE_ARTIFACT)
    return apply_local_sorting_profile(
        ApplyLocalSortingProfilePayload(filename=AUTO_PROFILE_FILENAME, preassign_mode="empty")
    )


# ─── Resort: a profile from what is in the exit bin ────────────────────────

# The most shapes whose size is looked up: one lookup each, from Hive or the
# local cache. The ones that could bring the most volume go first (by the
# size their name gives); the rest are sized by their name alone.
_RESORT_MAX_LOOKUPS = 200
_RESORT_LOOKUP_CHUNK = 50


def _resort_since() -> tuple[float, dict[str, Any]]:
    """Since when the running profile sorts (it was put in place then), and
    the sync state that says so."""
    sync_state = get_sorting_profile_sync_state() or {}
    since = parseTimestamp(sync_state.get("activated_at")) or parseTimestamp(sync_state.get("applied_at"))
    if since is None:
        raise HTTPException(status_code=400, detail="This machine does not know when its profile was put in place.")
    return since, sync_state


def _resort_window(since_override: Optional[str], until_override: Optional[str]) -> tuple[float, Optional[float], dict[str, Any]]:
    """The exit bin window a resort plans from: by default since the running
    profile was put in place (open-ended — everything exited so far). A
    problem run (a jam that sent good pieces to the wrong bins) can pollute
    that window for the NEXT resort; ``since_override``/``until_override``
    (ISO 8601) replan from an earlier, clean window instead — typically a past
    profile's own ``created_at``/``applied_at`` pair, found from its name in
    the description a resort leaves on the profile it made (Hive)."""
    if since_override is None:
        since, sync_state = _resort_since()
        return since, None, sync_state
    since = parseTimestamp(since_override)
    if since is None:
        raise HTTPException(status_code=400, detail="since is not a valid time.")
    until = parseTimestamp(until_override) if until_override else None
    if until_override and until is None:
        raise HTTPException(status_code=400, detail="until is not a valid time.")
    if until is not None and until <= since:
        raise HTTPException(status_code=400, detail="until must be after since.")
    return since, until, get_sorting_profile_sync_state() or {}


def _resort_shapes(since: float, until: Optional[float] = None) -> tuple[list[dict[str, Any]], int, int]:
    """The shapes in the exit bin since ``since`` (and before ``until`` when
    given), most pieces first, each with a ``preview_url`` when a piece of it
    had a picture; the exited pieces that had a part number, and those that
    had none."""
    import piece_records

    exit_cfg = get_exit_bin()
    exit_key = (
        (exit_cfg["layer_index"], exit_cfg["section_index"], exit_cfg["bin_index"])
        if isinstance(exit_cfg, dict)
        else None
    )
    counts = piece_records.exitedPartCountsSince(since, exit_key, until)
    previews = counts.get("previews") or {}
    shapes = groupByShape(counts["parts"])
    for shape in shapes:
        shape["preview_url"] = previews.get(shape["part_id"]) or next(
            (previews[v["part_id"]] for v in shape["variants"] if v["part_id"] in previews), None
        )
    return shapes, sum(shape["pieces"] for shape in shapes), counts["unidentified"]


def _exit_bin_shapes() -> tuple[list[dict[str, Any]], int, int]:
    """The shapes in the exit bin as the machine counts what is in it now
    (the bin's contents, not a time window): what a person emptying the bin
    would find. Most pieces first, each with a ``preview_url`` when one is
    known; the pieces that had a part number, and those that had none."""
    import piece_records
    from server.routers.bins import get_bin_contents

    cfg = get_exit_bin()
    if not isinstance(cfg, dict):
        raise HTTPException(status_code=400, detail="No exit bin is set, so there is nothing to list.")
    address = (cfg["layer_index"], cfg["section_index"], cfg["bin_index"])
    entry = next(
        (
            b
            for b in get_bin_contents().get("bins") or []
            if (b.get("layer_index"), b.get("section_index"), b.get("bin_index")) == address
        ),
        None,
    )
    pieces_of: dict[str, int] = {}
    previews: dict[str, tuple[int, str]] = {}
    unidentified = 0
    for item in (entry or {}).get("items") or []:
        count = int(item.get("count") or 0)
        part_id = item.get("part_id")
        if not part_id:
            unidentified += count
            continue
        part_id = str(part_id)
        pieces_of[part_id] = pieces_of.get(part_id, 0) + count
        url = item.get("brickognize_preview_url")
        if url and count > previews.get(part_id, (-1, ""))[0]:
            previews[part_id] = (count, str(url))
    names = piece_records.partNames(list(pieces_of))
    shapes = groupByShape([(pid, names.get(pid), n) for pid, n in pieces_of.items()])
    for shape in shapes:
        own = previews.get(shape["part_id"])
        shape["preview_url"] = (
            own[1]
            if own
            else next((previews[v["part_id"]][1] for v in shape["variants"] if v["part_id"] in previews), None)
        )
    return shapes, sum(shape["pieces"] for shape in shapes), unidentified


def _resort_source(
    source: Optional[str], since_override: Optional[str], until_override: Optional[str]
) -> tuple[list[dict[str, Any]], int, int, Optional[float], Optional[float], dict[str, Any]]:
    """The shapes a resort is planned from, with the window they came from
    (None, None for ``source == "bin"``, the bin's whole current content) and
    the sync state of the running profile."""
    if source == "bin":
        shapes, pieces, unidentified = _exit_bin_shapes()
        return shapes, pieces, unidentified, None, None, get_sorting_profile_sync_state() or {}
    if source not in (None, "window"):
        raise HTTPException(status_code=400, detail="source must be 'bin' or 'window'.")
    since, until, sync_state = _resort_window(since_override, until_override)
    shapes, pieces, unidentified = _resort_shapes(since, until)
    return shapes, pieces, unidentified, since, until, sync_state


def _shape_box(shape: dict[str, Any]) -> tuple[Optional[float], Optional[float], str]:
    """A shape's bounding box volume and longest axis, and where they are
    from: measured (Hive's dimensions of its own part number, else of its
    most seen variant), estimated (from the stud count in its name) or
    unknown."""
    import hive_metadata

    gc = shared_state.gc_ref
    candidates = [shape["part_id"]] + [v["part_id"] for v in shape["variants"] if v["part_id"] != shape["part_id"]][:2]
    for part in candidates:
        try:
            metadata = hive_metadata.getPieceMetadata(gc, part, None)
            volume = boxVolumeMm3(metadata)
        except Exception:
            metadata, volume = None, None
        if volume is not None:
            return volume, boxMaxDimensionMm(metadata), "measured"
    estimate = estimateBoxMm3(shape.get("part_name"))
    max_dimension = estimateMaxDimensionMm(shape.get("part_name"))
    return estimate, max_dimension, ("estimated" if estimate is not None else "unknown")


def _size(
    shape: dict[str, Any],
    volume: Optional[float],
    max_dimension: Optional[float],
    source: str,
    small_bin_limit: Optional[float],
) -> None:
    shape["box_mm3"] = round(volume) if volume is not None else None
    shape["box_source"] = source
    shape["max_dimension_mm"] = round(max_dimension, 1) if max_dimension is not None else None
    shape["large"] = isLarge(volume, max_dimension, small_bin_limit)
    shape["volume"] = round(volume * shape["pieces"]) if volume is not None else 0


def _measure(shapes: list[dict[str, Any]], small_bin_limit: Optional[float]) -> None:
    """Set ``box_mm3``, ``box_source``, ``max_dimension_mm``, ``large`` and
    ``volume`` (the exit bin's pieces of the shape together) on each shape.
    ``large`` also follows from a shape's longest axis against
    ``small_bin_limit`` (the tightest small-bin layer's max_dimension_mm): a
    long, thin shape (a tile) can have a small volume yet still be too long
    for a dense layer's bin. The shapes that could bring the most volume are
    looked up in Hive; the others are sized by their name."""
    from concurrent.futures import ThreadPoolExecutor

    for shape in shapes:
        guess = estimateBoxMm3(shape.get("part_name"))
        guess_dimension = estimateMaxDimensionMm(shape.get("part_name"))
        _size(shape, guess, guess_dimension, "estimated" if guess is not None else "unknown", small_bin_limit)
    worth = sorted(
        (shape for shape in shapes if shape["pieces"] >= MIN_PIECES),
        key=lambda shape: (-shape["volume"], -shape["pieces"]),
    )[:_RESORT_MAX_LOOKUPS]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for start in range(0, len(worth), _RESORT_LOOKUP_CHUNK):
            chunk = worth[start : start + _RESORT_LOOKUP_CHUNK]
            for shape, (volume, max_dimension, source) in zip(chunk, pool.map(_shape_box, chunk)):
                if source == "measured":
                    _size(shape, volume, max_dimension, source, small_bin_limit)


def _resort_target_state() -> tuple[bool, Optional[str]]:
    """(a Hive key to make profiles with is saved, why not)."""
    try:
        writeTarget()
    except HiveProfileError as exc:
        return False, exc.message
    return True, None


@router.post("/api/sorting-profiles/resort/plan")
def plan_resort_profile(
    since_override: Optional[str] = None, until_override: Optional[str] = None, source: Optional[str] = None
) -> dict[str, Any]:
    """What a resort profile made now would hold: every shape in the exit bin
    since the running profile was put in place, with its picture, size and
    pieces, the most volume first; the bins to choose from; and the plan's own
    choice (``included`` and ``address``): large shapes in the large bins,
    small ones in the small bins, small ones also in large bins that stay
    free. Nothing changes.

    ``since_override``/``until_override`` (ISO 8601) replan from an earlier
    window instead (see ``_resort_window``) — a run whose live result turned
    out unusable (a jam misrouted much of what it sorted) is replanned from
    the exit bin content an earlier, clean run actually used."""
    shapes, pieces, unidentified, since, until, sync_state = _resort_source(source, since_override, until_override)
    slots = bin_slots()
    _measure(shapes, smallBinLimitMm(slots))
    shapes.sort(key=lambda shape: (-shape["volume"], -shape["pieces"], shape["part_id"]))
    placed, _ = planPlacement(shapes, slots, MIN_PIECES)
    where = {shape["part_id"]: shape for shape in placed}
    for shape in shapes:
        hit = where.get(shape["part_id"])
        shape["included"] = hit is not None
        shape["address"] = list(hit["address"]) if hit else None
        shape["bin"] = binLabel(hit["address"]) if hit else None
        shape["bin_class"] = hit["bin_class"] if hit else None
    biggest = min((slot["per_section"] for slot in slots), default=0)
    bins = [
        {
            "address": list(slot["address"]),
            "bin": binLabel(slot["address"]),
            "bin_class": "large" if slot["per_section"] == biggest else "small",
        }
        for slot in slots
    ]
    has_key, key_problem = _resort_target_state()
    profile_name = sync_state.get("profile_name")
    return {
        "source": "bin" if source == "bin" else "window",
        "since": datetime.fromtimestamp(since, tz=timezone.utc).isoformat() if since is not None else None,
        "until": datetime.fromtimestamp(until, tz=timezone.utc).isoformat() if until is not None else None,
        "profile_name": profile_name,
        "new_profile_name": nextRunName(profile_name, set()),
        "exited_pieces": pieces + unidentified,
        "identified_pieces": pieces,
        "unidentified_pieces": unidentified,
        "min_pieces": MIN_PIECES,
        "bins": bins,
        "can_make_profile": has_key,
        "cannot_make_profile_because": key_problem,
        "shapes": shapes,
    }


class ResortAssignment(BaseModel):
    # A shape's bare part number, as the plan lists it, and the bin it is
    # given: (layer, section, bin). Shapes given the same bin share it.
    part_id: str
    address: list[int]


class ResortCreatePayload(BaseModel):
    assignments: list[ResortAssignment]
    # Replan from an earlier window instead of the running profile's own (see
    # plan_resort_profile/_resort_window) — must match what /resort/plan was
    # given, so the shapes it offered addresses for are the shapes found here.
    since_override: Optional[str] = None
    until_override: Optional[str] = None
    # The description credits "the exit bin under <name>"; with an override
    # window that is not necessarily the running profile, so a caller passes
    # the actual source's name (e.g. "StudSphere Run #7") to credit instead.
    source_profile_name_override: Optional[str] = None
    # "bin": the shapes are those in the exit bin's whole current content (as
    # /resort/plan?source=bin lists them), not a time window.
    source: Optional[str] = None


@router.post("/api/sorting-profiles/resort")
def create_resort_profile(payload: ResortCreatePayload) -> dict[str, Any]:
    """Make the resort profile on Hive from the shapes and bins chosen, put it
    in place and give each bin its shapes. The bins' assignments are emptied
    first."""
    if shared_state.gc_ref is None:
        raise HTTPException(status_code=500, detail="Global config not initialized.")
    shapes, pieces, unidentified, _since, _until, sync_state = _resort_source(
        payload.source, payload.since_override, payload.until_override
    )
    source_name = payload.source_profile_name_override or sync_state.get("profile_name")
    by_id = {shape["part_id"]: shape for shape in shapes}
    free = {tuple(slot["address"]) for slot in bin_slots()}
    placed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in payload.assignments:
        shape = by_id.get(item.part_id)
        address = tuple(item.address)
        if shape is None:
            raise HTTPException(status_code=400, detail=f"{item.part_id} is not in the exit bin.")
        if item.part_id in seen:
            raise HTTPException(status_code=400, detail=f"{item.part_id} is chosen twice.")
        if len(address) != 3 or address not in free:
            raise HTTPException(status_code=400, detail=f"{item.part_id} is given a bin that cannot be used.")
        seen.add(item.part_id)
        placed.append({**shape, "address": address})
    if not placed:
        raise HTTPException(status_code=400, detail="No part was chosen.")
    placed.sort(key=lambda shape: (shape["address"], -shape["pieces"], shape["part_id"]))
    groups = groupPlacements(placed)
    placed_pieces = sum(shape["pieces"] for shape in placed)
    try:
        target = writeTarget()
        name = nextRunName(sync_state.get("profile_name"), profileNames(target))
        document = buildHiveDocument(
            placed,
            name=name,
            description=(
                f"{len(placed)} part shapes in {len(groups)} bins, from the {pieces} pieces that were in the exit "
                f"bin under {source_name or 'the last profile'}. Colour and mold version do not matter."
            ),
        )
        created = createProfile(
            target, document, f"Made on the machine from the exit bin of {source_name or 'the last profile'}"
        )
    except HiveProfileError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc

    version = created.get("latest_version") if isinstance(created.get("latest_version"), dict) else {}
    applied = apply_sorting_profile(
        ApplySortingProfilePayload(
            target_id=target["id"],
            profile_id=created["id"],
            profile_name=created.get("name") or name,
            version_id=version.get("id"),
            version_number=version.get("version_number"),
            version_label=version.get("label"),
            preassign_mode="empty",
        )
    )
    assigned = assign_categories_to_bins([(group["category"], group["address"]) for group in groups])
    return {
        **applied,
        "profile_id": created["id"],
        "profile_name": created.get("name") or name,
        "web_url": created.get("web_url"),
        "shape_count": len(placed),
        "assigned_bins": assigned,
        "pieces_with_a_bin": placed_pieces,
        "identified_pieces": pieces,
    }


@router.delete("/api/sorting-profiles/local/{filename}")
def delete_local_sorting_profile(filename: str) -> dict[str, Any]:
    path = _safe_local_path(filename)
    if path.exists():
        try:
            path.unlink()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not delete profile: {exc}")
    return {"ok": True, "local_profiles": _list_local_profiles()}

