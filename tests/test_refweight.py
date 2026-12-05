import pytest
import ai.refweight as mod

CASES = [
    ("rfw_normalize", (1,)),
    ("rfw_cap_alloc", (1,)),
    ("rfw_panel_bind", (1,)),
    ("rfw_submit_snapshot", (1,)),
    ("rfw_per_image", (1,)),
    ("rfw_reproducible", (1,)),
    ("load_refweight", (1,)),
    ("build_refweight", (1,)),
    ("render_refweight", (1,)),
    ("validate_refweight", (1,)),
    ("metrics_refweight", (1,)),
    ("audit_refweight", (1,)),
    ("fallback_refweight", (1,)),
    ("determinism_refweight", (1,)),
    ("replay_refweight", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
