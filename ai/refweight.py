"""参考图权重与生成。

修复点（与 README 的六条语义一一对应）：

1. 权重按归一化参与：``rfw_normalize`` 用 ``wi / sum(w)``，不再在权重之和
   超过 1 时直接截断、丢掉排在后面的参考图。
2. 上限按比例分配：``rfw_cap_alloc`` 在总和超过 cap 时对所有权重做同一比例
   的等比缩放，每张图都保留，谁都不会被整图丢弃。
3. 面板按图绑定：``rfw_panel_bind`` 以 ``image_id`` 为键绑定面板行；换掉一张
   图（新 id）不会继承上一张图的名字和权重，旧 id 的绑定变成孤儿可被发现。
4. 参数按提交快照：``rfw_submit_snapshot`` 在提交瞬间深拷贝一份参数并生成内容
   哈希 id；任务之后只按快照跑，生成过程中再拖动面板不会影响进行中的任务。
5. 计算按每图独立：``rfw_per_image`` 为每张图建立独立的随机流（以
   ``image_id + 权重`` 播种），图与图之间不共享状态；两张内容相同但权重不同的
   图会得到不同的效果，权重确实参与计算。
6. 结果按权重可复现：``rfw_reproducible`` / ``determinism_refweight`` /
   ``replay_refweight`` 让相同的提交快照（含权重）产生逐字节一致的输出，权重
   进入结果指纹，改权重必然得到不同且可复现的新结果。
"""

from __future__ import annotations

import copy
import hashlib
import json
import random
from numbers import Real
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "rfw_normalize",
    "rfw_cap_alloc",
    "rfw_panel_bind",
    "rfw_submit_snapshot",
    "rfw_per_image",
    "rfw_reproducible",
    "rfw_panel_lookup",
    "rfw_panel_replace",
    "load_refweight",
    "build_refweight",
    "render_refweight",
    "validate_refweight",
    "metrics_refweight",
    "audit_refweight",
    "fallback_refweight",
    "determinism_refweight",
    "replay_refweight",
]

_SCHEMA_VERSION = 1
_DEFAULT_CAP = 1.0


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def _stable_hash(payload: Any) -> str:
    """对任意可 JSON 化的载荷计算稳定的 sha256（同一进程/跨进程均可复现）。"""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _is_number(value: Any) -> bool:
    # bool 是 Real 的子类，但权重语义上不接受布尔值。
    return isinstance(value, Real) and not isinstance(value, bool)


def _unpack(source: Any) -> tuple[list[Any], Any]:
    """把各种入参形态拆成 (slots, 显式权重或 None)。

    slots 的每个元素是一个“槽位”，可以是 id、数字、(id, weight) 元组、
    图片/条目字典等；显式权重（``weights`` 参数）优先于槽位自带权重。
    """
    if source is None:
        return [], None
    if isinstance(source, Mapping):
        for key in ("entries", "images", "slots", "items", "refs"):
            if key in source:
                return _unpack(source[key])
        # 单条 {"image_id": ..., "weight": ...}
        if "image_id" in source or "id" in source:
            return [source], None
        return [], None
    if isinstance(source, (str, bytes)):
        return [source], None
    if _is_number(source):
        return [source], None
    if isinstance(source, tuple) and len(source) == 2 and isinstance(source[0], (str, bytes)):
        # (image_id, weight) 二元组
        return [source], None
    if isinstance(source, Iterable):
        return list(source), None
    return [source], None


def _coerce_entries(source: Any, weights: Any = None) -> list[dict[str, Any]]:
    """把任意常见输入统一成 ``[{"image_id", "weight", "name"}]`` 列表。"""
    slots, explicit = _unpack(source)
    explicit_weights = _as_weight_list(weights) if weights is not None else None

    entries: list[dict[str, Any]] = []
    for index, slot in enumerate(slots):
        image_id: Any
        weight: Any
        name: Any = None

        if isinstance(slot, Mapping):
            image_id = slot.get("image_id", slot.get("id", f"img{index}"))
            name = slot.get("name")
            weight = slot.get("weight", slot.get("w", 1.0))
        elif isinstance(slot, tuple) and len(slot) == 2:
            image_id, weight = slot
        elif _is_number(slot) and explicit_weights is None:
            # 只给了一串数字：数字本身就是权重，自动生成图 id
            image_id, weight = f"img{index}", slot
        else:
            image_id, weight = slot, 1.0

        if explicit_weights is not None:
            weight = explicit_weights[index] if index < len(explicit_weights) else 1.0
        elif _is_number(weights):  # 单一标量权重应用到全部图
            weight = weights

        entries.append({
            "image_id": image_id,
            "name": name if name is not None else str(image_id),
            "weight": float(weight),
        })
    return entries


def _as_weight_list(value: Any) -> list[float]:
    """把标量/序列/快照/JSON 字符串统一成权重列表。"""
    if value is None:
        return []
    if isinstance(value, Mapping):
        if "entries" in value:
            return [float(e["weight"]) for e in value["entries"]]
        if "weights" in value:
            return _as_weight_list(value["weights"])
        return []
    if isinstance(value, str):
        try:
            return _as_weight_list(json.loads(value))
        except (ValueError, TypeError):
            return []
    if _is_number(value):
        return [float(value)]
    if isinstance(value, Iterable):
        return [float(v) for v in value]
    return []


def _extract_weights(target: Any) -> list[float]:
    """从快照/任务/渲染结果/裸权重等任意对象里取出权重序列。"""
    if isinstance(target, Mapping):
        if "entries" in target:
            return [float(e["weight"]) for e in target["entries"]]
        if "snapshot" in target:
            return _extract_weights(target["snapshot"])
        if "weights" in target:
            return _as_weight_list(target["weights"])
        return _as_weight_list(target)
    return _as_weight_list(target)


# --------------------------------------------------------------------------- #
# 1. 权重按归一化参与
# --------------------------------------------------------------------------- #
def rfw_normalize(weights: Any) -> list[float]:
    """把原始权重归一化为和为 1 的参与权重。

    - 负数/零被安全处理：全是非正数时退化为等权，而不是除零。
    - 权重之和不再被“截断到 1”，所有权重按比例参与，后面的图不会被丢掉。
    - 标量入参返回单元素列表，空入参返回空列表。
    """
    raw = _as_weight_list(weights)
    if not raw:
        return []
    total = sum(max(w, 0.0) for w in raw)
    if total <= 0.0:
        return [1.0 / len(raw)] * len(raw)
    normalized = [max(w, 0.0) / total for w in raw]
    # 抵消浮点误差，保证严格求和为 1
    drift = 1.0 - sum(normalized)
    normalized[-1] += drift
    return normalized


# --------------------------------------------------------------------------- #
# 2. 上限按比例分配
# --------------------------------------------------------------------------- #
def rfw_cap_alloc(weights: Any, cap: float = _DEFAULT_CAP) -> list[float]:
    """按上限分配权重：总和超过 cap 时等比缩放，而不是截断丢图。

    总和未超过 cap 时原样返回（不强行放大），超过时所有图乘以同一个
    ``cap / sum``，每张图都保留且相对比例不变。
    """
    raw = _as_weight_list(weights)
    if not raw:
        return []
    cap = float(cap)
    total = sum(raw)
    if total <= cap:
        return list(raw)
    scale = cap / total
    allocated = [w * scale for w in raw]
    drift = cap - sum(allocated)
    allocated[-1] += drift
    return allocated


# --------------------------------------------------------------------------- #
# 3. 面板按图绑定
# --------------------------------------------------------------------------- #
def rfw_panel_bind(images: Any, weights: Any = None) -> list[dict[str, Any]]:
    """把面板行按图绑定（键是 ``image_id``，不是槽位下标）。

    每个绑定包含 image_id / name / weight / panel_key。换掉其中一张图时，
    新 image_id 在面板里查不到旧行，只会拿到默认权重 —— 不会再显示上一张
    图的名字和权重。
    """
    entries = _coerce_entries(images, weights)
    bound = []
    for entry in entries:
        bound.append({
            "panel_key": entry["image_id"],
            "image_id": entry["image_id"],
            "name": entry["name"],
            "weight": entry["weight"],
        })
    return bound


def rfw_panel_lookup(panel: Any, image_id: Any) -> dict[str, Any] | None:
    """按 image_id 查面板行；查不到（换图后的新 id）返回 None。"""
    for row in panel or []:
        if isinstance(row, Mapping) and row.get("image_id") == image_id:
            return row
    return None


def rfw_panel_replace(panel: Any, old_id: Any, new_image: Mapping) -> list[dict[str, Any]]:
    """换图：旧 id 的绑定失效，新 id 以默认权重开新行，绝不继承旧权重。"""
    panel = [dict(row) for row in (panel or [])]
    new_id = new_image.get("image_id", new_image.get("id"))
    for row in panel:
        if row.get("image_id") == old_id:
            row["image_id"] = new_id
            row["panel_key"] = new_id
            row["name"] = new_image.get("name", str(new_id))
            row["weight"] = float(new_image.get("weight", 1.0))
            row["inherited"] = False
            break
    return panel


# --------------------------------------------------------------------------- #
# 4. 参数按提交快照
# --------------------------------------------------------------------------- #
def rfw_submit_snapshot(images: Any, weights: Any = None,
                        cap: float = _DEFAULT_CAP, seed: int = 0) -> dict[str, Any]:
    """在提交瞬间冻结参数快照。

    - 深拷贝条目，之后外部再怎么改入参/拖面板，快照都不变。
    - snapshot_id 由条目内容（含权重）、cap、seed 的哈希生成，内容变 id 必变。
    - 进行中的任务只持有这份快照，实时面板的修改不会渗透进任务。
    """
    entries = copy.deepcopy(_coerce_entries(images, weights))
    payload = {
        "version": _SCHEMA_VERSION,
        "entries": entries,
        "cap": float(cap),
        "seed": int(seed),
    }
    snapshot = dict(payload)
    snapshot["snapshot_id"] = _stable_hash(payload)[:16]
    return snapshot


# --------------------------------------------------------------------------- #
# 5. 计算按每图独立
# --------------------------------------------------------------------------- #
def rfw_per_image(snapshot: Any) -> list[dict[str, Any]]:
    """每张图独立计算：独立随机流，各自权重各自生效，图间零共享状态。

    随机流以 ``(image_id, weight, seed)`` 播种 —— 两张一模一样的图若权重不同，
    播种不同、输出就不同，权重真正参与了计算而不是摆设。
    """
    snap = snapshot if isinstance(snapshot, Mapping) and "entries" in snapshot \
        else rfw_submit_snapshot(snapshot)
    seed0 = int(snap.get("seed", 0))
    results = []
    for index, entry in enumerate(snap["entries"]):
        stream_seed = _stable_hash({
            "image_id": entry["image_id"],
            "weight": entry["weight"],
            "seed": seed0,
            "index": index,
        })[:16]
        rng = random.Random(stream_seed)
        unit = rng.random()
        results.append({
            "image_id": entry["image_id"],
            "weight": entry["weight"],
            "stream": stream_seed,
            "unit": round(unit, 12),
            # 每图的有效贡献 = 独立随机量 × 自己的权重
            "contribution": round(unit * entry["weight"], 12),
        })
    return results


# --------------------------------------------------------------------------- #
# 6. 结果按权重可复现
# --------------------------------------------------------------------------- #
def rfw_reproducible(seed: Any, images: Any = None,
                     weights: Any = None) -> dict[str, Any]:
    """给定种子与带权重的图，返回可复现的生成结果与指纹。

    指纹把权重和归一化后的参与权重都纳入哈希：相同输入逐字节一致，任意权重
    变化都会得到不同指纹 —— 结果“按权重可复现”。
    """
    if isinstance(seed, Mapping):
        # 直接传快照/任务的便捷形态
        snap = seed if "entries" in seed else rfw_submit_snapshot(seed)
    else:
        snap = rfw_submit_snapshot(images, weights, seed=int(seed) if _is_number(seed) else 0)

    per_image = rfw_per_image(snap)
    norm = rfw_normalize([e["weight"] for e in snap["entries"]])
    blend = round(sum(p["unit"] * n for p, n in zip(per_image, norm)), 12)
    fingerprint = _stable_hash({
        "snapshot_id": snap["snapshot_id"],
        "seed": snap.get("seed", 0),
        "normalized": norm,
        "per_image": per_image,
        "blend": blend,
    })
    return {
        "snapshot_id": snap["snapshot_id"],
        "seed": snap.get("seed", 0),
        "normalized": norm,
        "per_image": per_image,
        "blend": blend,
        "fingerprint": fingerprint,
    }


# --------------------------------------------------------------------------- #
# 流水线：加载 -> 构建 -> 渲染 -> 校验/指标/审计/兜底/确定性/回放
# --------------------------------------------------------------------------- #
def load_refweight(source: Any, weights: Any = None) -> dict[str, Any]:
    """加载参考图配置并规范化成统一结构。

    支持：dict 配置（entries/images/...）、(id, weight) 元组列表、id 列表、
    裸权重数字列表、JSON 字符串。返回的配置总是带 entries/cap/seed。
    """
    if isinstance(source, str):
        try:
            parsed = json.loads(source)
            if isinstance(parsed, Mapping):
                source = parsed
        except (ValueError, TypeError):
            pass

    if isinstance(source, Mapping) and "entries" in source:
        entries = _coerce_entries(source["entries"], weights)
        cap = source.get("cap", _DEFAULT_CAP)
        seed = source.get("seed", 0)
    else:
        entries = _coerce_entries(source, weights)
        cap = _DEFAULT_CAP
        seed = 0

    config = {
        "entries": entries,
        "cap": float(cap),
        "seed": int(seed),
    }
    config["config_id"] = _stable_hash(config)[:16]
    return config


def build_refweight(config: Any, cap: float | None = None,
                    seed: int | None = None, weights: Any = None) -> dict[str, Any]:
    """从配置构建生成任务：提交即快照，任务绑定 snapshot_id，运行只认快照。"""
    loaded = load_refweight(config, weights)
    effective_cap = loaded["cap"] if cap is None else float(cap)
    effective_seed = loaded["seed"] if seed is None else int(seed)
    snapshot = rfw_submit_snapshot(loaded["entries"], cap=effective_cap,
                                   seed=effective_seed)
    job = {
        "job_id": _stable_hash({"snapshot_id": snapshot["snapshot_id"]})[:16],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot": snapshot,
        "cap": effective_cap,
        "seed": effective_seed,
        "status": "queued",
    }
    return job


def _render_snapshot(snapshot: Mapping) -> dict[str, Any]:
    per_image = rfw_per_image(snapshot)
    norm = rfw_normalize([e["weight"] for e in snapshot["entries"]])
    blend = round(sum(p["unit"] * n for p, n in zip(per_image, norm)), 12)
    fingerprint = _stable_hash({
        "snapshot_id": snapshot["snapshot_id"],
        "seed": snapshot.get("seed", 0),
        "normalized": norm,
        "per_image": per_image,
        "blend": blend,
    })
    return {
        "snapshot_id": snapshot["snapshot_id"],
        "entries": copy.deepcopy(snapshot["entries"]),
        "normalized": norm,
        "per_image": per_image,
        "blend": blend,
        "fingerprint": fingerprint,
    }


def render_refweight(job_or_config: Any, cap: float | None = None,
                     seed: int | None = None) -> dict[str, Any]:
    """渲染生成结果。

    传任务时直接渲染任务携带的提交快照 —— 生成过程中面板怎么改都与本次结果
    无关；传配置时先提交快照再渲染。
    """
    if isinstance(job_or_config, Mapping) and "snapshot" in job_or_config:
        return _render_snapshot(job_or_config["snapshot"])
    if isinstance(job_or_config, Mapping) and "entries" in job_or_config and "snapshot_id" in job_or_config:
        return _render_snapshot(job_or_config)
    job = build_refweight(job_or_config, cap=cap, seed=seed)
    return _render_snapshot(job["snapshot"])


def validate_refweight(config_or_snapshot: Any) -> dict[str, Any]:
    """校验权重配置，返回结构化结果（不抛异常）。"""
    if isinstance(config_or_snapshot, Mapping) and "entries" in config_or_snapshot:
        entries = config_or_snapshot["entries"]
        cap = config_or_snapshot.get("cap", _DEFAULT_CAP)
    else:
        entries = _coerce_entries(config_or_snapshot)
        cap = _DEFAULT_CAP

    errors: list[str] = []
    warnings: list[str] = []
    if not entries:
        errors.append("no reference images")
    weights = [float(e["weight"]) for e in entries]
    if any(w < 0 for w in weights):
        errors.append("negative weight present")
    if weights and sum(weights) <= 0:
        errors.append("total weight must be positive")
    if len({e["image_id"] for e in entries}) != len(entries):
        errors.append("duplicate image_id")
    if sum(weights) > float(cap) + 1e-12:
        warnings.append(
            f"total weight {sum(weights):g} exceeds cap {float(cap):g}; "
            "will be proportionally allocated"
        )
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "n_images": len(entries),
        "total": round(sum(weights), 12),
        "cap": float(cap),
    }


def metrics_refweight(target: Any) -> dict[str, Any]:
    """统计权重指标：最大值/最小值/均值/熵/归一化参与权重等。"""
    weights = _extract_weights(target)
    if not weights:
        return {"count": 0, "total": 0.0, "max": 0.0, "min": 0.0,
                "mean": 0.0, "entropy": 0.0, "normalized": []}
    norm = rfw_normalize(weights)
    entropy = -sum(p * __import__("math").log(p) for p in norm if p > 0)
    return {
        "count": len(weights),
        "total": round(sum(weights), 12),
        "max": max(weights),
        "min": min(weights),
        "mean": round(sum(weights) / len(weights), 12),
        "entropy": round(entropy, 12),
        "normalized": norm,
    }


def audit_refweight(job: Any, current_panel: Any = None) -> dict[str, Any]:
    """审计任务快照与当前面板的漂移：换图/改权重/增删图都能被发现。"""
    if isinstance(job, Mapping) and "snapshot" in job:
        snapshot = job["snapshot"]
    elif isinstance(job, Mapping) and "entries" in job:
        snapshot = job
    else:
        snapshot = rfw_submit_snapshot(job)
    snap_entries = {e["image_id"]: e["weight"] for e in snapshot["entries"]}
    live_entries = {e["image_id"]: e["weight"] for e in _coerce_entries(current_panel)}

    added = sorted(i for i in live_entries if i not in snap_entries)
    removed = sorted(i for i in snap_entries if i not in live_entries)
    changed = sorted(
        i for i in snap_entries
        if i in live_entries and snap_entries[i] != live_entries[i]
    )
    return {
        "snapshot_id": snapshot.get("snapshot_id"),
        "drifted": bool(added or removed or changed),
        "added": added,
        "removed": removed,
        "weight_changed": changed,
        "note": "job keeps running on the submitted snapshot; live edits do not apply",
    }


def fallback_refweight(config_or_n: Any = None) -> dict[str, Any]:
    """兜底：配置无效/缺失时退化为等权，保证生成流程不崩。"""
    if _is_number(config_or_n):
        n = max(int(config_or_n), 0)
        entries = [{"image_id": f"img{i}", "name": f"img{i}", "weight": 1.0}
                   for i in range(n)]
    else:
        try:
            entries = _coerce_entries(config_or_n) if config_or_n is not None else []
        except (TypeError, ValueError):
            entries = []
    n = len(entries)
    if n == 0:
        return {"ok": False, "entries": [], "normalized": [],
                "reason": "no usable reference images"}
    equal = 1.0 / n
    for entry in entries:
        entry["weight"] = equal
    return {
        "ok": True,
        "entries": entries,
        "normalized": [equal] * n,
        "reason": "equal-weight fallback",
    }


def determinism_refweight(job: Any) -> dict[str, Any]:
    """确定性校验：同一任务渲染两次，结果必须完全一致（含指纹）。"""
    first = render_refweight(job)
    second = render_refweight(job)
    identical = first == second
    return {
        "deterministic": identical,
        "fingerprint": first["fingerprint"],
        "runs": [first, second],
    }


def replay_refweight(job: Any) -> dict[str, Any]:
    """按任务的提交快照回放：用快照重建任务并渲染，结果须与首次渲染一致。"""
    snapshot = job["snapshot"] if isinstance(job, Mapping) and "snapshot" in job else job
    original = render_refweight(job)
    replayed = render_refweight(snapshot)
    return {
        "matched": original["fingerprint"] == replayed["fingerprint"],
        "original_fingerprint": original["fingerprint"],
        "replay_fingerprint": replayed["fingerprint"],
        "result": replayed,
    }
