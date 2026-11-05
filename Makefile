# vgi-aws — codegen, lint and test orchestration.
#
#   make codegen      # regenerate vgi_aws/manifest.json from the pinned botocore
#   make report       # show what codegen would expose and drop, without writing
#   make lint         # ruff check + format check
#   make test-unit    # pytest (no network)
#   make coverage     # pytest with branch coverage
#   make test-integration  # SQL tests; requires the native VGI extension

.PHONY: codegen report lint test test-unit coverage test-integration

codegen:
	.venv/bin/python tools/generate_manifest.py --emit

report:
	.venv/bin/python tools/generate_manifest.py --dropped

lint:
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .

test: test-unit

test-unit:
	.venv/bin/pytest -q

coverage:
	.venv/bin/pytest -q --cov --cov-report=term-missing

test-integration:
	uv run --locked tools/test_native.py
