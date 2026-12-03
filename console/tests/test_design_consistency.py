"""设计规范各文件保持一致（用户 2026-12-03：“有更新所有文件也同步更新”“文件需要保持一致性”）。

DESIGN.md 开头的令牌、.impeccable/design.json 里的颜色、规格包 tokens.json（本机有时）都必须与
console/static/style.css 的 :root 一致；验收标准文件 acceptance.json 结构完整。详见 DESIGN.md §13、§14。
"""
import json

from console.tests.ui_audit import accept, consistency


def test_design_files_match_style_tokens():
    problems, _notes = consistency.check()
    assert not problems, "设计规范文件和 style.css 令牌不一致（按 DESIGN.md §14 同步）：\n" + "\n".join(problems)


def test_checker_catches_mismatch(tmp_path, monkeypatch):
    """检查器本身：DESIGN.md 颜色、design.json 写死的颜色、规格包字号不一致都要认出来。"""
    (tmp_path / "style.css").write_text(":root {\n  --bg-page: #f5f6f8;\n  --text-muted: #656b75;  /* 注释 */\n"
                                        "  --r-card: 12px;\n  --fs-tiny: 12px;\n}\n", encoding="utf-8")
    (tmp_path / "DESIGN.md").write_text('---\nname: x\ncolors:\n  bg-page: "#F5F6F8"\n  text-muted: "#767D88"\n'
                                        'rounded:\n  card: "12px"\n---\n# x\n', encoding="utf-8")
    (tmp_path / "design.json").write_text(json.dumps({"c": [{"css": ".a { color: #E5E7EB; background: #F5F6F8; }"}]}),
                                          encoding="utf-8")
    spec = tmp_path / "tokens.json"
    spec.write_text(json.dumps({"color": {"bg": {"page": "#f5f6f8"}}, "typography": {"scale": {"tiny": {"size": 11}}}}),
                    encoding="utf-8")
    monkeypatch.setattr(consistency, "STYLE", tmp_path / "style.css")
    monkeypatch.setattr(consistency, "DESIGN", tmp_path / "DESIGN.md")
    monkeypatch.setattr(consistency, "IMPECCABLE", tmp_path / "design.json")
    monkeypatch.setattr(consistency, "SPEC_TOKENS", spec)
    problems, _notes = consistency.check()
    assert len(problems) == 3, problems
    assert any("text-muted" in item for item in problems)
    assert any("#E5E7EB" in item for item in problems)
    assert any("tiny=11px" in item for item in problems)


def test_acceptance_standard_is_complete():
    standard = accept.load_standard()
    zero = standard["always_zero"]
    assert {"side-stripe", "native-dialog", "touch-target", "tiny-text", "page-overflow"} <= set(zero["patterns"])
    assert "color-contrast" in zero["axe"] and "native-dialog" in zero["static"]
    assert len(standard["manual_checklist"]) >= 6
    baseline = standard["baseline"]
    # 必须为 0 的规则不能登记进基线放过去。
    assert not set(baseline["axe"]) & set(zero["axe"]) and not set(baseline["patterns"]) & set(zero["patterns"])


def test_judge_flags_new_locations_only():
    standard = {"always_zero": {"axe": ["color-contrast"], "patterns": ["side-stripe"], "static": ["native-dialog"]},
                "baseline": {"axe": {"label": ["旧页·电脑｜.a"]}, "patterns": {}, "known_failing_tests": ["t::old"]}}
    measured = {"axe": {"label": {"impact": "critical", "locations": ["旧页·电脑｜.a"]},
                        "region": {"impact": "moderate", "locations": ["新页·电脑｜.b"]}},
                "patterns": {}, "static": {}}
    rows = {row["name"]: row for row in accept.judge(standard, measured, ["t::old"], tests_ran=True, consistency=[])}
    assert rows["axe label（严重）"]["ok"]           # 基线里的旧问题不拦
    assert not rows["axe region（一般）"]["ok"]       # 新位置拦下
    assert rows["axe color-contrast"]["ok"]
    assert all(row["ok"] for row in rows.values() if row["kind"] in ("测试", "规范一致"))  # 已知失败不拦
    failing = accept.judge(standard, measured, ["t::old", "t::new"], tests_ran=True, consistency=["x 不一致"])
    assert [row["kind"] for row in failing if not row["ok"]].count("测试") == 1
    assert any(row["kind"] == "规范一致" and not row["ok"] for row in failing)
