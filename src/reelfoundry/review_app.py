"""Local review page: `reel review` (Streamlit, localhost only).

Shows what each story is waiting on and offers the same actions as the CLI. Approve is
only ever the user's click. At gate 3, Reject first shows Claude's redo plan and its cost;
nothing is spent on the redo until Confirm.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from reelfoundry.app import AGENT_ERRORS, build_orchestrator
from reelfoundry.models import Stage
from reelfoundry.review import gate_view, story_rows
from reelfoundry.studio import Studio

load_dotenv()  # API keys for real runs (never shown)


def _args() -> tuple[Path, Path]:
    ap = argparse.ArgumentParser()
    ap.add_argument("--studio", default=os.environ.get("REEL_STUDIO", "studio"))
    ap.add_argument("--config", default=os.environ.get("REEL_CONFIG", "config/pipeline.yaml"))
    a, _ = ap.parse_known_args(sys.argv[1:])
    return Path(a.studio), Path(a.config)


STUDIO, CONFIG = _args()
studio = Studio(STUDIO)

st.set_page_config(page_title="ReelFoundry review", layout="wide")


def act(label: str, fn, *args):
    """Run an orchestrator action with a spinner; show agent errors instead of a traceback."""
    try:
        with st.spinner(f"{label}…"):
            state = fn(*args)
    except AGENT_ERRORS as e:
        st.session_state["flash"] = ("error", str(e))
    else:
        st.session_state["flash"] = ("ok", f"{state.story}: now {state.stage.value}")
    st.session_state.pop("plan", None)
    st.rerun()


# ---------- sidebar: stories ----------

rows = story_rows(studio)
st.sidebar.title("ReelFoundry")
st.sidebar.caption(f"Studio: {STUDIO.resolve().name}")
if not rows:
    st.sidebar.info("No stories yet: `reel new <name>` creates a brief.")
    st.stop()
labels = {r.label: r.name for r in rows}
picked = st.sidebar.radio("Stories", list(labels), key="story")
story = labels[picked]

if flash := st.session_state.pop("flash", None):
    (st.success if flash[0] == "ok" else st.error)(flash[1])

# ---------- main: what the story waits on ----------

view = gate_view(studio, story)
st.title(story)
st.subheader(view.heading)
cols = st.columns(3)
cols[0].metric("Stage", view.stage.value if view.stage else "not started")
cols[1].metric("Reel version", f"v{view.version}")
cols[2].metric("Spent", f"${view.cost_usd:.2f}")
if view.dry_run:
    st.caption("Dry run: placeholder pictures and clips, nothing paid.")

if view.video:
    left, right = st.columns([1, 2])
    left.video(str(view.video))
    for img in view.images:
        right.image(str(img), caption=img.name)
elif view.images:
    for img in view.images:
        st.image(str(img), caption=img.name)
for title, text in view.texts.items():
    with st.expander(title, expanded=title in ("Storyboard", "Summary") or "Review" in title):
        st.markdown(text)


def orch(dry_run: bool):
    return build_orchestrator(STUDIO, CONFIG, dry_run)


# ---------- actions ----------

st.divider()
if view.kind == "not_started":
    dry = st.checkbox("Dry run (free placeholders)", key="dry")
    st.caption("A real run writes the storyboard (about $0.02–0.25) and stops at gate 1.")
    if st.button("Run", type="primary", key="run"):
        act("Running", orch(dry).run, story, dry)

elif view.kind in ("needs_input", "stopped"):
    use_dry = view.dry_run and view.stage != Stage.DRAFT
    if st.button("Run", type="primary", key="run"):
        act("Running", orch(use_dry).run, story, use_dry)

elif view.kind in ("storyboard", "characters"):
    a, b = st.columns(2)
    if a.button("Approve", type="primary", key="approve"):
        act("Approving and continuing", orch(view.dry_run).approve, story)
    notes = b.text_area("Notes for a redo", key="notes")
    if b.button("Reject with notes", key="reject", disabled=not (notes or "").strip()):
        act("Redoing", orch(view.dry_run).reject, story, notes)

elif view.kind == "reel":
    a, b = st.columns(2)
    if a.button("Approve the final cut", type="primary", key="approve"):
        act("Finalising", orch(view.dry_run).approve, story)
    notes = b.text_area("What should change?", key="notes")
    if b.button("Plan the redo", key="plan_btn", disabled=not (notes or "").strip()):
        try:
            with st.spinner("Asking the reviewer…"):
                st.session_state["plan"] = orch(view.dry_run).plan_rejection(story, notes)
        except AGENT_ERRORS as e:
            st.error(str(e))
    rp = st.session_state.get("plan")
    if rp is not None and rp.notes == notes:
        who = "Claude" if rp.source == "claude" else "shot numbers in the notes"
        b.markdown(f"**Redo plan** ({who}){': ' + rp.plan.summary if rp.plan.summary else ''}")
        lines = [f"- {r.shot_id}: new {r.level} — {r.note}" for r in rp.plan.shots]
        b.markdown("\n".join(lines) or "- no shots: re-edit only")
        if rp.plan.edit_note:
            b.caption(f"Editor: {rp.plan.edit_note}")
        if any(r.level == "storyboard" for r in rp.plan.shots):
            b.caption("The storyboard goes back to gate 1 for your approval.")
        b.markdown(f"Estimated cost: **up to ${rp.est_cost_usd:.2f}** (cached work is free)")
        if b.button("Confirm redo", type="primary", key="confirm"):
            act("Redoing", orch(view.dry_run).reject, story, notes, rp)

elif view.kind == "final":
    if st.button("Reopen (back to gate 3)", key="reopen"):
        act("Reopening", orch(view.dry_run).reopen, story)

with st.expander("History"):
    st.code("\n".join(view.history) or "(none)")
