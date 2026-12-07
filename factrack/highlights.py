"""Highlights (factrack SPEC 9.4): for each title and language, how many of its master's notes are of each kind and
its first spoiler-free ones, so an app can let people find titles by their facts without reading every bundle.
The same rule as the community repository's tools/build.py."""

FORMAT = "factrack-highlights/0.2"
TOP = 3


def text_in(note: dict, lang: str) -> str | None:
    """The note's words in `lang`: its own, or a translation; None when it has neither."""
    if note.get("lang") == lang:
        t = note.get("text")
        return t if isinstance(t, str) and t else None
    tr = (note.get("translations") or {}).get(lang)
    t = tr.get("text") if isinstance(tr, dict) else None
    return t if isinstance(t, str) and t else None


def _langs(notes: list[dict]) -> list[str]:
    out = set()
    for n in notes:
        if isinstance(n.get("lang"), str):
            out.add(n["lang"])
        out |= {k for k in (n.get("translations") or {}) if isinstance(k, str)}
    return sorted(out)


def highlights(bundle: dict) -> dict:
    """language -> {"kinds", "top"} from the bundle's ranked master; empty when it has no usable notes."""
    by_id = {n["id"]: n for n in bundle.get("notes") or [] if isinstance(n, dict) and isinstance(n.get("id"), str)}
    master = [by_id[i] for i in bundle.get("official") or [] if isinstance(i, str) and i in by_id]
    out = {}
    for lang in _langs(master):
        usable = [n for n in master if text_in(n, lang)]
        if not usable:
            continue
        kinds: dict[str, int] = {}
        for n in usable:
            c = n.get("category") if isinstance(n.get("category"), str) and n.get("category") else "other"
            kinds[c] = kinds.get(c, 0) + 1
        top = []
        for n in usable:
            if n.get("spoiler"):
                continue
            src = (n.get("sources") or [{}])[0]
            name = src.get("name") if isinstance(src, dict) and isinstance(src.get("name"), str) else ""
            top.append({"id": n["id"], "text": text_in(n, lang),
                        "category": n.get("category") if isinstance(n.get("category"), str) and n.get("category") else "other",
                        "start_ms": n.get("start_ms") if isinstance(n.get("start_ms"), int) else 0, "source": name})
            if len(top) == TOP:
                break
        out[lang] = {"kinds": dict(sorted(kinds.items())), "top": top}
    return out
