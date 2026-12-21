"""The web app: `reel app` (Streamlit, localhost only). The file keeps its old name.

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

from reelfoundry import library
from reelfoundry.app import AGENT_ERRORS, build_orchestrator
from reelfoundry.archive import archive, archived, restore
from reelfoundry.config import load_config
from reelfoundry.models import Stage
from reelfoundry.music import MAX_MB as MUSIC_MAX_MB
from reelfoundry.music import redo_note, save_track
from reelfoundry.review import (
    REF_TYPES,
    BriefForm,
    CharacterRow,
    Upload,
    form_from_brief,
    gate_view,
    has_sheet,
    library_characters,
    save_brief,
    saved_refs,
    stage_short,
    stage_words,
    story_rows,
)
from reelfoundry.setup import MUSIC_EXTS, blockers, checks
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

st.set_page_config(page_title="ReelFoundry", layout="wide")


def act(label: str, fn, *args):
    """Run an orchestrator action, listing each step live (what it makes, what is spent so
    far); show agent errors instead of a traceback."""
    box = st.status(f"{label}…", expanded=True)

    def progress(line: str) -> None:
        box.write(line)
        box.update(label=f"{label}: {line}")

    owner = getattr(fn, "__self__", None)  # the Orchestrator the action belongs to
    if owner is not None and hasattr(owner, "on_progress"):
        owner.on_progress = progress
    try:
        state = fn(*args)
    except AGENT_ERRORS as e:
        box.update(label=f"{label}: stopped", state="error")
        st.session_state["flash"] = ("error", str(e))
    else:
        box.update(label=f"{label}: done", state="complete")
        st.session_state["flash"] = ("ok", f"{state.story}: {stage_words(state.stage)}")
        st.session_state["select"] = state.story  # its sidebar label changed with the stage
    st.session_state.pop("plan", None)
    st.rerun()


def blocked(dry: bool) -> str:
    """Why an action that may run agents can't start yet ('' if it can)."""
    missing = blockers(CFG, dry_run=dry)
    if not missing:
        return ""
    names = ", ".join(c.name for c in missing)
    return f"Not ready: {names} missing (see Setup in the sidebar)." + (
        "" if dry else " A dry run works without keys."
    )


def music_upload(where, key: str) -> Path | None:
    """Upload box + licence box + Add button. Returns the saved track, if one was added."""
    n = st.session_state.get("music_added", 0)  # a new key empties the box after each add
    up = where.file_uploader(
        "Add a music track",
        type=sorted(e.lstrip(".") for e in MUSIC_EXTS),
        key=f"{key}_file{n}",
        max_upload_size=MUSIC_MAX_MB,
    )
    ok = where.checkbox("I own this track or have a licence to use it", key=f"{key}_licence{n}")
    if where.button("Add to the music library", key=f"{key}_add", disabled=up is None):
        track, problems = save_track(CFG, up.name, up.getvalue(), ok)
        if problems:
            where.error("\n".join(f"- {p}" for p in problems))
            return None
        st.session_state["flash"] = ("ok", f"Added {track.name} to the music library")
        st.session_state["music_added"] = n + 1
        return track
    return None


def orch(dry_run: bool):
    return build_orchestrator(STUDIO, CONFIG, dry_run)


# ---------- the brief form ----------

CHAR_ROWS = 4
CFG = load_config(CONFIG)
MAX_REFS = int((CFG.raw.get("images", {}) or {}).get("max_character_refs", 4))


def brief_form(initial: BriefForm, story: str | None, dry: bool, ask_dry: bool) -> None:
    """New story (story=None) or edit a brief that has not run or needs input.
    ask_dry False: the story keeps its own mode (dry), no checkbox."""
    new = story is None
    k = "f_" if new else "e_"  # separate keys: the new form never inherits an edit
    with st.form(f"{k}form"):
        st.caption("Fields marked * are required; everything else can be left blank.")
        name = (
            st.text_input(
                "Story name *",
                key=f"{k}name",
                placeholder="dog-meets-snow",
                help="Folder name: lowercase letters, numbers and dashes",
            )
            if new
            else story
        )
        title = st.text_input("Title *", initial.title, key=f"{k}title")
        st.markdown("**Characters \\***")
        lib = library_characters(studio)
        st.caption(
            (f"In your library: {', '.join(lib)}. For these the name is enough. " if lib else "")
            + "For anyone new, describe their look (and voice, if they speak): they are "
            "added to the library and get a character sheet at gate 2."
        )
        rows = initial.characters + [CharacterRow("")] * (CHAR_ROWS - len(initial.characters))
        chars = []
        for i, row in enumerate(rows[:CHAR_ROWS]):
            c = st.columns([3, 2, 4, 3])
            chars.append(
                CharacterRow(
                    c[0].text_input(
                        "Name",
                        row.name,
                        key=f"{k}c{i}_name",
                        label_visibility="visible" if i == 0 else "collapsed",
                    ),
                    c[1].text_input(
                        "Role",
                        row.role,
                        key=f"{k}c{i}_role",
                        placeholder="lead",
                        label_visibility="visible" if i == 0 else "collapsed",
                    ),
                    c[2].text_input(
                        "Look (if new)",
                        row.look,
                        key=f"{k}c{i}_look",
                        label_visibility="visible" if i == 0 else "collapsed",
                    ),
                    c[3].text_input(
                        "Voice (if new)",
                        row.voice,
                        key=f"{k}c{i}_voice",
                        label_visibility="visible" if i == 0 else "collapsed",
                    ),
                )
            )
        photos: dict[int, list] = {}
        with st.expander("Optional: reference photos of new characters"):
            st.caption(
                f"Up to {MAX_REFS} photos or drawings per new character. The Art Director "
                "draws their character sheet from these. Location and camera details are "
                "removed before anything is saved or sent."
            )
            for i, row in enumerate(rows[:CHAR_ROWS]):
                label = f"Character {i + 1}" + (f": {row.name}" if row.name else "")
                if row.name and has_sheet(studio, row.name):
                    st.caption(f"{label}: already has a character sheet, so no photos needed")
                    continue
                saved = saved_refs(studio, row.name) if row.name else []
                if saved:
                    st.caption(f"{label}: saved photos")
                    st.image([str(p) for p in saved], width=80)
                photos[i] = st.file_uploader(
                    label,
                    type=REF_TYPES,
                    accept_multiple_files=True,
                    key=f"{k}c{i}_refs",
                    max_upload_size=10,  # review.REF_MAX_BYTES
                )
        length = st.slider(
            "Reel length (seconds)",
            5,
            90,
            initial.length_sec,
            key=f"{k}len",
            help="15–45 is the sweet spot: shorter is easier to keep consistent",
        )
        genre = st.text_input(
            "Genre *",
            initial.genre,
            key=f"{k}genre",
            placeholder="slapstick comedy, surreal fantasy, festive…",
        )
        goal = st.text_input(
            "Goal *",
            initial.goal,
            key=f"{k}goal",
            placeholder="What should viewers feel or do? Laugh and share…",
        )
        story_idea = st.text_area(
            "Story idea *",
            initial.story,
            key=f"{k}story",
            placeholder="A few sentences, as rough as you like.",
        )
        with st.expander("Optional: tone, dialogue, sound, must-haves"):
            tone = st.text_input("Tone & style", initial.tone, key=f"{k}tone")
            dialogue = st.text_area(
                "Dialogue / voiceover",
                initial.dialogue,
                key=f"{k}dialogue",
                help="none, narrator or character lines, and the language. Rough lines are "
                "fine: the Story Director writes the exact words. About 2 words per second.",
            )
            sound = st.text_input(
                "Sound",
                initial.sound,
                key=f"{k}sound",
                placeholder="door creak, rain on the window…",
            )
            must = st.text_area("Must have (one per line)", initial.must_have, key=f"{k}must")
            avoid = st.text_area("Avoid (one per line)", initial.avoid, key=f"{k}avoid")
        if ask_dry:
            dry = st.checkbox("Dry run (free placeholders)", dry, key=f"{k}dry")
        a, b = st.columns(2)
        save = a.form_submit_button("Save brief", key=f"{k}save")
        run = b.form_submit_button("Save and run", type="primary", key=f"{k}run")
        st.caption(
            "Save is free. A real run writes the storyboard (about $0.02–0.25) and stops at "
            "gate 1 for your approval."
        )
    if not (save or run):
        return
    form = BriefForm(title, chars, length, genre, goal, story_idea, tone, dialogue, sound,
                     must, avoid)  # fmt: skip
    uploads = {i: [Upload(f.name, f.getvalue()) for f in fs or []] for i, fs in photos.items()}
    problems = save_brief(studio, name or "", form, new=new, photos=uploads, max_refs=MAX_REFS)
    if problems:
        st.error("\n".join(f"- {p}" for p in problems))
        return
    st.session_state["select"] = name
    st.session_state["mode"] = None
    if run and (why := blocked(dry)):
        st.session_state["flash"] = ("error", f"{name}: brief saved, but not run. {why}")
        st.rerun()
    if run:
        act("Running", orch(dry).run, name, dry)
    st.session_state["flash"] = ("ok", f"{name}: brief saved")
    st.rerun()


# ---------- the Characters view ----------


def characters_view() -> None:
    st.title("Characters")
    if st.button("Back to stories", key="char_back"):
        st.session_state["mode"] = None
        st.rerun()
    st.caption(
        "Every character in the library and the sheet each story reuses. A redraw makes a "
        "new sheet beside the old one; nothing changes until you press Keep new."
    )
    rows = library.cards(studio, MAX_REFS)
    if not rows:
        st.info("No characters yet: each story's gate 2 adds its new characters.")
    for c in rows:
        st.divider()
        st.subheader(c.name)
        used = ", ".join(f"{s} ({stg.value if stg else 'not started'})" for s, stg in c.stories)
        st.caption(f"Used in: {used}" if used else "Not used in any story yet")
        if c.new is not None:
            old, new = st.columns(2)
            old.image(str(c.sheet), caption="Current sheet")
            new.image(str(c.new), caption="Redraw: not used until you keep it")
            k, d = st.columns(2)
            if k.button("Keep new", type="primary", key=f"keep_{c.slug}"):
                library_step(library.keep, c)
            if d.button("Discard", key=f"discard_{c.slug}"):
                library_step(library.discard, c)
        elif c.sheet is not None:
            st.image(str(c.sheet), caption="Approved sheet")
        else:
            st.caption("No sheet yet: it is drawn at gate 2 of the first story that uses it.")
        if c.refs:
            st.image([str(r) for r in c.refs], width=80, caption=["photo"] * len(c.refs))
        if c.previous is not None and c.new is None:
            if st.button("Put the earlier sheet back", key=f"undo_{c.slug}"):
                library_step(library.undo, c)
        if c.sheet is not None:
            change_character(c)


def library_step(fn, c) -> None:
    try:
        fn(studio, c.slug)
    except AGENT_ERRORS as e:
        st.session_state["flash"] = ("error", str(e))
    else:
        done = {"keep": "kept the redraw", "discard": "discarded the redraw",
                "undo": "put the earlier sheet back"}[fn.__name__]  # fmt: skip
        after = "" if fn.__name__ == "discard" else " " + library.after_change(c)
        st.session_state["flash"] = ("ok", f"{c.name}: {done}.{after}")
    st.rerun()


def change_character(c) -> None:
    with st.expander(f"Change {c.name}"):
        look = st.text_area("Look (what the sheet is drawn from)", c.look, key=f"look_{c.slug}")
        if st.button("Save look", key=f"savelook_{c.slug}", disabled=look.strip() == c.look):
            try:
                library.set_look(studio, c.slug, look)
            except AGENT_ERRORS as e:
                st.error(str(e))
            else:
                st.session_state["flash"] = ("ok", f"{c.name}: look saved. Redraw to use it.")
                st.rerun()
        ups = st.file_uploader(
            f"Reference photos (up to {MAX_REFS} in all)",
            type=REF_TYPES,
            accept_multiple_files=True,
            key=f"photos_{c.slug}",
            max_upload_size=10,
        )
        if st.button("Add photos", key=f"addphotos_{c.slug}", disabled=not ups):
            problems = library.add_photos(
                studio, c.slug, [Upload(f.name, f.getvalue()) for f in ups], MAX_REFS
            )
            if problems:
                st.error("\n".join(f"- {p}" for p in problems))
            else:
                st.session_state["flash"] = ("ok", f"{c.name}: photos added. Redraw to use them.")
                st.rerun()
        notes = st.text_area("What should change in the redraw?", key=f"notes_{c.slug}")
        dry = st.checkbox("Dry run (free placeholder)", False, key=f"dry_{c.slug}")
        cost = 0.0 if dry else library.redraw_cost(CFG)
        why = blocked(dry)
        if why:
            st.warning(why)
        st.caption(
            "Drawn from the current sheet, the look, the style guide and the photos. "
            "If you keep it, stories that haven't drawn their keyframes yet use it."
        )
        if st.button(
            f"Redraw (about ${cost:.2f})",
            key=f"redraw_{c.slug}",
            disabled=bool(why) or not notes.strip() or c.new is not None,
        ):
            try:
                with st.spinner(f"Drawing {c.name}…"):
                    library.redraw(studio, CFG, c.slug, notes, dry_run=dry)
            except AGENT_ERRORS as e:
                st.error(str(e))
            else:
                st.session_state["flash"] = (
                    "ok",
                    f"{c.name}: redraw ready. Keep it or discard it.",
                )
                st.rerun()


# ---------- sidebar: stories ----------

rows = story_rows(studio)
st.sidebar.title("ReelFoundry")
st.sidebar.caption(f"Studio: {STUDIO.resolve().name}")
if st.sidebar.button("New story", key="new_story", width="stretch"):
    st.session_state["mode"] = "new"
if st.sidebar.button("Characters", key="characters", width="stretch"):
    st.session_state["mode"] = "characters"
SETUP = checks(CFG)
with st.sidebar.expander(
    "Setup" + ("" if all(c.ok for c in SETUP) else " · needs a look"),
    expanded=any(c.level == "missing" for c in SETUP),
):
    for c in SETUP:
        st.caption(f"{c.mark} **{c.name}**: {c.detail}")
    st.caption("Keys go in .env next to config/; the page only checks whether they are set.")
    if music_upload(st, "setup_music"):
        st.rerun()
if sel := st.session_state.pop("select", None):
    st.session_state["story"] = next((r.label for r in rows if r.name == sel), None)
labels = {r.label: r.name for r in rows}
picked = None
if rows:
    picked = st.sidebar.radio(
        "Stories", list(labels), key="story", on_change=lambda: st.session_state.update(mode=None)
    )
if gone := archived(studio):
    with st.sidebar.expander(f"Archived ({len(gone)})"):
        for name in gone:
            if st.button(f"Restore {name}", key=f"restore_{name}"):
                try:
                    restore(studio, name)
                except AGENT_ERRORS as e:
                    st.session_state["flash"] = ("error", str(e))
                else:
                    st.session_state["flash"] = ("ok", f"{name}: restored")
                    st.session_state["select"] = name
                st.rerun()
if st.session_state.get("mode") == "characters":
    if flash := st.session_state.pop("flash", None):
        (st.success if flash[0] == "ok" else st.error)(flash[1])
    characters_view()
    st.stop()
if not rows or st.session_state.get("mode") == "new":
    if flash := st.session_state.pop("flash", None):
        (st.success if flash[0] == "ok" else st.error)(flash[1])
    st.title("New story")
    if rows and st.button("Cancel", key="f_cancel"):
        st.session_state["mode"] = None
        st.rerun()
    brief_form(BriefForm(), None, dry=True, ask_dry=True)
    st.stop()
story = labels[picked]

if flash := st.session_state.pop("flash", None):
    (st.success if flash[0] == "ok" else st.error)(flash[1])

# ---------- main: what the story waits on ----------

view = gate_view(studio, story)
st.title(story)
st.subheader(view.heading)
cols = st.columns(3)
cols[0].metric("Stage", stage_short(view.stage), help=stage_words(view.stage))
cols[1].metric("Reel version", f"v{view.version}")
cols[2].metric("Spent", f"${view.cost_usd:.2f}")
if view.dry_run:
    st.caption("Dry run: placeholder pictures and clips, nothing paid.")


def show_image(where, img: Path) -> None:
    try:
        size = {"width": 270} if img.name == "cover.jpg" else {}  # the cover is a phone screen
        where.image(str(img), caption=img.name, **size)
    except Exception:  # noqa: BLE001  a broken file never takes the page down
        where.caption(f"{img.name}: could not be shown")


if view.video:
    left, right = st.columns([1, 2])
    left.video(str(view.video))
    for img in view.images:
        show_image(right, img)
elif view.kind == "characters":
    for img in view.images:
        refs = view.refs.get(img.name, [])
        if not refs:
            show_image(st, img)
            continue
        sheet, photos = st.columns([3, 1])
        show_image(sheet, img)
        photos.caption("Drawn from your reference photos")
        photos.image([str(p) for p in refs], width=120)
elif view.images:
    for img in view.images:
        show_image(st, img)
for title, text in view.texts.items():
    open_ = title in ("Storyboard", "Instagram post") or "Review" in title
    with st.expander(title, expanded=open_):
        if title == "Instagram post" and view.caption is not None:
            st.caption("Caption: the copy button is at the top right of the box")
            st.code(view.caption, language=None, wrap_lines=True)
        st.markdown(text)


# ---------- actions ----------

st.divider()
if view.kind == "not_started":
    dry = st.checkbox("Dry run (free placeholders)", True, key="dry")  # a first click is free
    st.caption(
        "Untick for a real run: it writes the storyboard (about $0.02–0.25) and stops at gate 1."
    )
    why = blocked(dry)
    if why:
        st.warning(why)
    if st.button("Run", type="primary", key="run", disabled=bool(why)):
        act("Running", orch(dry).run, story, dry)
    with st.expander("Edit the brief"):
        brief_form(form_from_brief(studio, story), story, dry=False, ask_dry=True)

elif view.kind in ("needs_input", "stopped"):
    use_dry = view.dry_run and view.stage != Stage.DRAFT
    why = blocked(use_dry)
    if why:
        st.warning(why)
    if st.button("Run", type="primary", key="run", disabled=bool(why)):
        act("Running", orch(use_dry).run, story, use_dry)
    if view.kind == "needs_input":
        with st.expander("Edit the brief", expanded=True):
            brief_form(form_from_brief(studio, story), story, dry=use_dry, ask_dry=False)

elif view.kind in ("storyboard", "characters"):
    a, b = st.columns(2)
    fc = orch(True).forecast(story)  # estimating needs no agents: never the paid ones
    if fc is not None:
        a.markdown(fc.summary())
        for line in fc.details()[1:]:
            (a.warning if line.startswith("Over budget") else a.caption)(line)
    why = blocked(view.dry_run)
    if why:
        a.warning(why)
    if a.button("Approve", type="primary", key="approve", disabled=bool(why)):
        act("Approving and continuing", orch(view.dry_run).approve, story)
    notes = b.text_area("Notes for a redo", key="notes")
    if b.button("Reject with notes", key="reject", disabled=bool(why) or not (notes or "").strip()):
        act("Redoing", orch(view.dry_run).reject, story, notes)

elif view.kind == "reel":
    a, b = st.columns(2)
    why = blocked(view.dry_run)
    if why:
        a.warning(why)
    a.caption(
        "Approving also writes the Instagram caption and cover"
        + (" (free in a dry run)." if view.dry_run else " (about $0.02).")
    )
    if a.button("Approve the final cut", type="primary", key="approve", disabled=bool(why)):
        act("Finalising", orch(view.dry_run).approve, story)
    with a.expander("Optional: add music"):
        st.caption(
            "The reel already has Gemini's voices, effects and ambience. For music under "
            "the whole reel, upload a track you own or may use: it joins the music library "
            "and the notes box gets a re-edit note to plan and confirm (an edit-only redo)."
        )
        if track := music_upload(st, "gate3_music"):
            st.session_state["pending_notes"] = redo_note(track)
            st.rerun()
    if pending := st.session_state.pop("pending_notes", None):
        st.session_state["notes"] = pending
    notes = b.text_area("What should change?", key="notes")
    if b.button("Plan the redo", key="plan_btn", disabled=bool(why) or not (notes or "").strip()):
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
    a, b = st.columns(2)
    final = studio.paths(story).final
    for f, mime in ((final / f"{story}.mp4", "video/mp4"), (final / "cover.jpg", "image/jpeg")):
        if f.exists():
            a.download_button(
                f"Download {f.name}", f.read_bytes(), f.name, mime, key=f"dl_{f.suffix}"
            )
    if a.button("Reopen (back to gate 3)", key="reopen"):
        act("Reopening", orch(view.dry_run).reopen, story)
    post_notes = b.text_input(
        "Rewrite the post", key="post_notes", placeholder="shorter, more playful…"
    )
    why = blocked(view.dry_run)
    if why:
        b.warning(why)
    if b.button(
        "Rewrite (free in a dry run)" if view.dry_run else "Rewrite (about $0.02)",
        key="post_btn",
        disabled=bool(why) or not (post_notes or "").strip(),
    ):
        act("Rewriting the post", orch(view.dry_run).post, story, post_notes)

with st.expander("History"):
    st.code("\n".join(view.history) or "(none)")

with st.expander("Archive this story"):
    st.caption(
        f"Moves {story} out of the list into _archive/, keeping every file. Restore it from "
        "Archived in the sidebar. Characters, caches and music stay where they are."
    )
    sure = st.checkbox(f"Yes, archive {story}", key="archive_sure")
    if st.button("Archive", key="archive", disabled=not sure):
        try:
            archive(studio, story)
        except AGENT_ERRORS as e:
            st.error(str(e))
        else:
            st.session_state["flash"] = ("ok", f"{story}: archived")
            st.session_state.pop("story", None)
            st.rerun()
