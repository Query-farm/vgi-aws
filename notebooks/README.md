# Executable SQL examples

| Notebook | Question |
| --- | --- |
| [Who owns the running instances?](01_who_owns_running_instances.ipynb) | How do regional inventory counts and Owner-tag coverage change with the selected environment? |

The notebook reads twelve explicitly synthetic EC2 instances from a disposable
local Moto server through the real VGI AWS worker. SQL retrieves reservations,
flattens instances and tags, selects an environment, and reconciles ownership
counts. No real AWS account or credentials are required. The companion fixture
creates resources only on its fresh loopback server; its seed API clients always
use that explicit local endpoint and dummy credentials. Worker reads also use
that endpoint and an explicit dummy secret, with ambient credentials disabled.

The logical fixture is reproducible, while Moto generates new instance IDs and
timestamps each run. Saved outputs contain synthetic identifiers. The example
does not execute a live AWS mode, estimate costs, or assess service health.

## Run from this directory

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), copy or
download the complete `notebooks/` directory, and run:

```sh
cd notebooks
uv sync --frozen
uv run --frozen python execute.py
```

This folder is independently runnable: no worker checkout, root `.venv`, or
build step is needed. Internet access is needed to install dependencies and
download the community VGI extension and pinned worker revision. The notebook
environment locks published Haybarn 2.0.0rc11, Moto 5.1.17 and visualization tools.
The literal SQL launcher is:

```text
uvx --python 3.13 --with vgi-python==0.51.1 --from git+https://github.com/Query-farm/vgi-aws@3139f11e1086d1c1cc4d6a357048d4418e48a65a vgi-aws
```

`uvx` creates a separate worker environment with its required Haybarn 1.5 filter
engine. The SQL client remains on Haybarn 2.0. The Git revision and SDK pin were
verified together through the actual notebook. Upgrade them deliberately in the
visible ATTACH cell and rerun both populations before replacing saved outputs.

For an interactive editor, select `notebooks/.venv/bin/python`, or register it:

```sh
uv run --frozen python -m ipykernel install --user --name vgi-aws-notebooks --display-name "Python (vgi-aws notebooks)"
```

The execution runner uses a temporary kernel specification, starts in this
directory, and writes saved outputs only after every cell succeeds. It does not
require a globally registered kernel. Cleanup closes the SQL connection and
stops the local fixture server.

## Environment experiment

```sh
uv run --frozen python execute.py --parameters '{"TARGET_ENV": "dev"}' --output-dir validation/dev
```

The default is `TARGET_ENV = "prod"`. Changing it selects the development rows
of the same logical fixture. Compare running counts and missing-owner fractions;
generated instance IDs will differ. Parameter overrides require a separate
output directory so they cannot replace the default. Experiment copies include
assets, helpers, the runner, and the locked environment files. Charts and logs
are ignored; the primary notebook retains embedded outputs.

The complete fixture definitions are visible in
[notebook_support.py](notebook_support.py). Domain retrieval and transformation
remain in visible SQL cells. [STANDARD.md](STANDARD.md) describes the presentation
conventions used across these examples.

## SQL credential isolation

The notebook creates Haybarn with a fresh temporary `secret_directory` and
`allow_persistent_secrets=False` before attaching workers. It fully drains and
checks an empty secret inventory, then creates only explicitly `TEMPORARY`
public fixture secrets and verifies their `persistent=false`, `storage=memory`
metadata. Cleanup removes the temporary directory after closing the connection.
Existing user SQL secrets are neither read, modified nor deleted.
