"""Render dashboard tĩnh (Jinja2) — một file index.html tự chứa, mở được bằng file://."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from vnsignal.backtest import ASSUMPTIONS

PACKAGE_DIR = Path(__file__).resolve().parent
CHART_LIB = PACKAGE_DIR / "static" / "lightweight-charts.standalone.production.js"
CHART_LIB_VERSION = "5.4.0"


def _pct(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "chưa có dữ liệu"
    text = f"{x * 100:+.2f}%" if signed else f"{x * 100:.1f}%"
    return text.replace(".", ",")


def _vnd(x: float | None) -> str:
    return "chưa có dữ liệu" if x is None else f"{x:,.0f}".replace(",", ".")


def _script_json(data: Any) -> str:
    """JSON an toàn để nhúng trong <script>: chặn đóng thẻ sớm."""
    return (
        json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        .replace("</", "<\\/")
        .replace("<!--", "<\\!--")
    )


def verdict_text(block: dict[str, Any]) -> str:
    s, b = block["strategy"], block["buy_and_hold"]
    if s.get("cagr") is None or b.get("cagr") is None:
        return "Chưa có dữ liệu để so sánh."
    better = s["cagr"] > b["cagr"]
    text = (
        f"Chiến lược {'TỐT HƠN' if better else 'KÉM HƠN'} buy-and-hold: CAGR {_pct(s['cagr'])} "
        f"so với {_pct(b['cagr'])}."
    )
    if not better and s["max_drawdown"] > b["max_drawdown"]:
        text += (
            f" Bù lại, chiến lược có CAGR thấp hơn nhưng drawdown nhỏ hơn "
            f"({_pct(s['max_drawdown'])} so với {_pct(b['max_drawdown'])})."
        )
    elif better and s["max_drawdown"] < b["max_drawdown"]:
        text += f" Tuy nhiên drawdown lớn hơn ({_pct(s['max_drawdown'])} so với {_pct(b['max_drawdown'])})."
    else:
        text += f" Drawdown: {_pct(s['max_drawdown'])} so với {_pct(b['max_drawdown'])}."
    return text


def environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(PACKAGE_DIR / "templates")),
        autoescape=select_autoescape(["html", "j2"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["pct"] = _pct
    env.filters["vnd"] = _vnd
    env.globals["verdict_text"] = verdict_text
    return env


def _chart_lib() -> str:
    return CHART_LIB.read_text(encoding="utf-8").replace("</script", "<\\/script")


def render_site(summary: dict[str, Any], charts: dict[str, Any], markers: dict[str, list] | None = None) -> str:
    lib = _chart_lib()
    template = environment().get_template("index.html.j2")
    markers = markers or {}
    return template.render(
        summary=summary,
        assumptions=ASSUMPTIONS,
        chart_lib=lib,
        chart_lib_version=CHART_LIB_VERSION,
        data_json=_script_json({"charts": charts, "markers": markers, "tickers": {
            t: {"stop_loss": v.get("stop_loss"), "take_profit": v.get("take_profit")}
            for t, v in summary["tickers"].items()
        }}),
    )


def render_track(summary: dict[str, Any], track: dict[str, Any]) -> str:
    template = environment().get_template("kiem-chung.html.j2")
    return template.render(summary=summary, track=track)


def write_site(
    output_dir: Path | str, summary: dict[str, Any], charts: dict[str, Any], summary_text: str,
    track: dict[str, Any] | None = None,
) -> Path:
    out = Path(output_dir)
    (out / "data").mkdir(parents=True, exist_ok=True)
    index = out / "index.html"
    markers = {t: v["markers"][-60:] for t, v in (track or {}).get("tickers", {}).items()}
    index.write_text(render_site(summary, charts, markers), encoding="utf-8", newline="\n")
    if track is not None:
        (out / "kiem-chung.html").write_text(render_track(summary, track), encoding="utf-8", newline="\n")
    (out / "data" / "summary.json").write_text(summary_text, encoding="utf-8", newline="\n")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return index
