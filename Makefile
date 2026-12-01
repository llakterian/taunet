.PHONY: test all run digest import

test:
	python3 -m pytest -q

all:
	python3 -m taunet.cli run

digest:
	python3 -m taunet.cli digest

# Seed the durable baseline: make import FILE=fixtures/programs.csv
import:
	python3 -m taunet.cli import $(FILE)

typecheck:
	python3 -m mypy taunet

serve:
	python3 -m taunet.cli serve-mcp --port 8765