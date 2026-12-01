# The lab is pinned as a git submodule: ArmorerLabs/break-your-agents-memory at 30bcfdf.
LAB     := third_party/break-your-agents-memory
LAB_SHA := 30bcfdf
VENV    := .venv
PY      := $(VENV)/bin/python

.PHONY: setup check-pin lab-tests reproduce test

setup: check-pin
	python3 -m venv $(VENV)
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -e "$(LAB)[dev]" -e ".[dev]"

check-pin:
	git submodule update --init $(LAB)
	test "`git -C $(LAB) rev-parse --short=7 HEAD`" = "$(LAB_SHA)"

# Their own offline test suite, unmodified.
lab-tests:
	cd $(LAB) && ../../$(VENV)/bin/pytest

# Their fixtures and replay modes on both topologies, offline and free.
reproduce:
	$(PY) -m calib.reproduce

# Our tests (offline).
test:
	$(PY) -m pytest
