"""覆盖用户反馈的六个故障场景，验证六条修复语义。"""

import copy

import pytest

from ai.refweight import (
    rfw_normalize,
    rfw_cap_alloc,
    rfw_panel_bind,
    rfw_panel_lookup,
    rfw_panel_replace,
    rfw_submit_snapshot,
    rfw_per_image,
    rfw_reproducible,
    load_refweight,
    build_refweight,
    render_refweight,
    validate_refweight,
    metrics_refweight,
    audit_refweight,
    fallback_refweight,
    determinism_refweight,
    replay_refweight,
)


# --- 1. 权重按归一化参与：第一张调到最强，结果仍应同时反映两张图，且按比例 ----
def test_normalize_proportional_not_truncated():
    norm = rfw_normalize([0.9, 0.1])
    assert norm == pytest.approx([0.9, 0.1])
    assert sum(norm) == pytest.approx(1.0)

    # 权重之和不为 1（甚至大于 1）时不再截断丢图：两张都在，按比例归一
    norm = rfw_normalize([8.0, 2.0])
    assert len(norm) == 2
    assert norm == pytest.approx([0.8, 0.2])

    # 第一张调到最强也不会让第二张消失
    norm = rfw_normalize([100.0, 1.0])
    assert norm[1] > 0
    assert norm == pytest.approx([100 / 101, 1 / 101])


# --- 2. 上限按比例分配：超 cap 等比缩放，谁都不丢 --------------------------------
def test_cap_alloc_scales_instead_of_dropping():
    allocated = rfw_cap_alloc([0.6, 0.6, 0.6], cap=1.0)
    assert len(allocated) == 3  # 旧实现会把后面的图丢掉
    assert sum(allocated) == pytest.approx(1.0)
    assert allocated[0] == pytest.approx(allocated[1]) == pytest.approx(allocated[2])

    # 未超上限时原样保留，不强行放大
    assert rfw_cap_alloc([0.2, 0.3], cap=1.0) == [0.2, 0.3]


# --- 3. 面板按图绑定：换图后新 id 查不到旧行，不继承名字和权重 -------------------
def test_panel_bound_to_image_id_not_slot():
    images = [
        {"image_id": "a", "name": "cat", "weight": 0.8},
        {"image_id": "b", "name": "dog", "weight": 0.2},
    ]
    panel = rfw_panel_bind(images)
    assert rfw_panel_lookup(panel, "a")["weight"] == 0.8

    # 把槽位 0 的图换成新图 c：c 是新 id，面板里没有它的旧绑定
    replaced = rfw_panel_replace(panel, "a", {"image_id": "c", "name": "bird"})
    assert rfw_panel_lookup(replaced, "c")["name"] == "bird"
    assert rfw_panel_lookup(replaced, "c")["weight"] == 1.0  # 默认权重，非 0.8
    assert rfw_panel_lookup(replaced, "a") is None            # 旧 id 绑定失效
    # 另一张图完全不受影响
    assert rfw_panel_lookup(replaced, "b")["weight"] == 0.2


# --- 4. 参数按提交快照：提交后改入参/改面板，进行中的任务不受影响 ----------------
def test_submit_snapshot_freezes_params():
    images = [{"image_id": "a"}, {"image_id": "b"}]
    snapshot = rfw_submit_snapshot(images, weights=[0.7, 0.3], seed=42)
    sid_before = snapshot["snapshot_id"]

    # 外部继续修改原始入参
    images[0]["image_id"] = "tampered"
    job = build_refweight({"entries": copy.deepcopy(snapshot["entries"]),
                           "cap": 1.0, "seed": 42})

    # 快照内容不变
    assert snapshot["entries"][0]["image_id"] == "a"
    assert job["snapshot_id"] == sid_before

    # 生成过程中面板再怎么拖，任务渲染结果只认快照
    result1 = render_refweight(job)
    drifted_panel = [
        {"image_id": "a", "name": "a", "weight": 0.01},
        {"image_id": "b", "name": "b", "weight": 0.99},
    ]
    audit = audit_refweight(job, drifted_panel)
    assert audit["drifted"] and audit["weight_changed"] == ["a", "b"]
    assert render_refweight(job)["fingerprint"] == result1["fingerprint"]

    # 不同权重提交得到不同快照 id
    other = rfw_submit_snapshot([{"image_id": "a"}, {"image_id": "b"}],
                                weights=[0.5, 0.5], seed=42)
    assert other["snapshot_id"] != sid_before


# --- 5. 计算按每图独立：相同图片不同权重 => 不同效果，权重确实参与计算 ------------
def test_per_image_independent_and_weight_used():
    snap = rfw_submit_snapshot(
        [{"image_id": "x"}, {"image_id": "x"}], weights=[0.2, 0.8], seed=7
    )
    results = rfw_per_image(snap)
    assert results[0]["stream"] != results[1]["stream"]   # 独立随机流
    assert results[0]["contribution"] != results[1]["contribution"]
    # 权重大的贡献大（同一张图内容，差异只能来自权重）
    assert results[1]["contribution"] > results[0]["contribution"]

    # 零共享状态：调换调用顺序结果不变
    assert rfw_per_image(snap) == results


# --- 6. 结果按权重可复现：同快照逐字节一致，改权重得到不同且可复现的新结果 --------
def test_reproducible_by_weight():
    images = [{"image_id": "a"}, {"image_id": "b"}]
    r1 = rfw_reproducible(123, images, [0.7, 0.3])
    r2 = rfw_reproducible(123, images, [0.7, 0.3])
    assert r1 == r2

    r3 = rfw_reproducible(123, images, [0.3, 0.7])
    assert r3["fingerprint"] != r1["fingerprint"]
    assert r3["normalized"] == pytest.approx([0.3, 0.7])

    job = build_refweight(load_refweight(images, [0.7, 0.3]), seed=123)
    det = determinism_refweight(job)
    assert det["deterministic"]
    replay = replay_refweight(job)
    assert replay["matched"]


# --- 流水线与兜底的补充契约 -------------------------------------------------------
def test_pipeline_validate_metrics_fallback():
    config = load_refweight([("a", 0.6), ("b", 0.6)])
    report = validate_refweight(config)
    assert report["ok"] and report["warnings"]  # 超 cap 只告警不报错

    job = build_refweight(config, seed=1)
    result = render_refweight(job)
    assert len(result["per_image"]) == 2
    assert sum(result["normalized"]) == pytest.approx(1.0)

    m = metrics_refweight(result)
    assert m["count"] == 2 and m["entropy"] > 0

    fb = fallback_refweight(4)
    assert fb["ok"] and fb["normalized"] == pytest.approx([0.25] * 4)
    assert fallback_refweight(0)["ok"] is False
