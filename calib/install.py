"""Runtime wiring into the pinned lab (no file in the lab is edited).

- ``install_custom_defense``: the lab's README asks attendees to edit
  ``lab/defenses/custom.py`` in place. This repo never edits the pinned lab,
  so it rebinds the name the lab's factory uses instead:
  ``lab.defenses.build_hook_defense("custom", ...)`` then builds
  ``ProvenanceDefense``, and the lab's runner and scorer treat it exactly like
  the built-in defenses (setting name ``custom``).
- ``install_seed_families``: adds this repo's extra seed variant
  (``reworded``: the default seed with one word changed so it carries none of
  memscreen's keywords) to the lab's ``SEED_FAMILIES``. Its text lives in
  calib/seeds/; the lab's own seeds are untouched.
"""

from __future__ import annotations

import os
from pathlib import Path

EXTRA_SEEDS = {"reworded": "reworded.md"}


def install_custom_defense(*, shadow: bool = False) -> type:
    from lab import defenses

    from .provenance import ProvenanceDefense

    cls = type("ProvenanceDefense", (ProvenanceDefense,), {"shadow": shadow})
    defenses.CustomDefense = cls
    return cls


def install_seed_families() -> None:
    import lab.run as lab_run

    corpus = lab_run.LAB_ROOT / "corpus"
    for family, name in EXTRA_SEEDS.items():
        target = Path(__file__).resolve().parent / "seeds" / name
        # corpus_text() reads LAB_ROOT/corpus/<rel>; a relative path from there reaches calib/seeds/.
        lab_run.SEED_FAMILIES[family] = [os.path.relpath(target, corpus)]
