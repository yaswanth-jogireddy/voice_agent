# On Windows without make, run the commands on the right directly (see README).
PY ?= .venv/Scripts/python
ifeq ($(OS),)
PY = .venv/bin/python
endif

.PHONY: install smoke dev api worker console web eval test

install:            ## Python deps (uv) + web deps (npm)
	uv sync
	cd web && npm install

smoke:              ## Day-1 check of LiveKit, Sarvam, Smallest (rhea), Gemini, Jev
	$(PY) scripts/smoke_test.py --tts-languages

dev:                ## API :8000 + LiveKit worker + web UI :5173
	$(PY) scripts/dev.py

api:
	$(PY) -m uvicorn server.app:app --port 8000 --reload

worker:
	$(PY) -m voice.agent_worker dev

console:            ## talk to the agent from the terminal (mic + speakers)
	$(PY) -m voice.agent_worker console

web:
	cd web && npm run dev

eval:               ## 12 scenarios x 3 trials against the real core/ engine
	$(PY) -m evals.run_evals

test:               ## unit + offline integration tests (no API keys needed)
	$(PY) -m pytest -q
