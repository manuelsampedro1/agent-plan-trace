.PHONY: test lint build smoke

test:
	PYTHONPATH=src python3 -m unittest discover -s tests

lint:
	python3 -m py_compile src/agent_plan_trace/*.py tests/*.py

build:
	python3 -m compileall -q src tests

smoke:
	PYTHONPATH=src python3 -m agent_plan_trace examples/agent-plan.md --diff examples/sample.diff --commands examples/commands.txt --closeout examples/closeout.md --min-score 80 --fail-on high
	PYTHONPATH=src python3 -m agent_plan_trace examples/agent-plan.md --diff examples/sample.diff --closeout examples/closeout.md --proof-packet examples/proof-packet.json --min-score 80 --fail-on high
