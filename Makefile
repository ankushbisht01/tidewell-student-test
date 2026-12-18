# Tidewell Markets kit. Run `make help`. Variables: START, END, DAY, HOURS, DATA, OUT.
PYTHON ?= .venv/bin/python
TW     := $(PYTHON) -m tidewell
DATA   ?= data/parquet
START  ?= 2023-09-04
END    ?= 2023-09-08
DAY    ?= $(END)
HOURS  ?= 24
OUT    ?= results/latest
IMAGE  ?= tidewell-kit

.PHONY: help setup test policy-schedule policy-schedule-status download convert record finalize benchmark baseline flat evaluate faults \
        latency-curve memory leakage train retrain-time features paper first-run docker-build \
        docker-benchmark docker-evaluate docker-memory docker-retrain-time

help:          ## list targets
	@grep -E '^[a-z0-9-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/'

setup:         ## create .venv and install the kit (needs uv: https://docs.astral.sh/uv/)
	uv venv --python 3.12 .venv && uv pip install --python $(PYTHON) -e ".[ml,dev]"

test:          ## run the harness's own tests
	$(PYTHON) -m pytest -q

policy-schedule: ## REQUIRED on day 1: activate the three-times-a-day policy check (macOS)
	$(PYTHON) -m tidewell.schedule --install

policy-schedule-status: ## is the scheduled policy check active? which checks ran today?
	$(PYTHON) -m tidewell.schedule --status

download:      ## archive days START..END (bookTicker archive: 2023-05-16 to 2024-03-30)
	$(TW) download --start $(START) --end $(END) && $(TW) convert --data-dir $(DATA)

convert:       ## convert downloaded zips to Parquet
	$(TW) convert --data-dir $(DATA)

record:        ## record the live feed until Ctrl-C (or for HOURS hours, if given)
	$(TW) record --out data/live_parts $(if $(filter command line environment,$(origin HOURS)),--hours $(HOURS),)

finalize:      ## merge recorded parts into daily Parquet files in DATA
	$(TW) finalize --parts data/live_parts --out $(DATA)

benchmark:     ## this machine's speed factor
	$(TW) benchmark

baseline:      ## the desk's imbalance rule on START..END
	$(TW) evaluate --strategy strategies/imbalance.py:Imbalance --start $(START) --end $(END) --data-dir $(DATA) --out results/baseline_imbalance

flat:          ## the do-nothing baseline on START..END
	$(TW) evaluate --strategy strategies/flat.py:Flat --start $(START) --end $(END) --data-dir $(DATA) --out results/baseline_flat

evaluate:      ## your submission on START..END (gates G1 G2 G5 G6)
	$(TW) evaluate --submission submission.toml --start $(START) --end $(END) --data-dir $(DATA) --out $(OUT)

faults:        ## your submission with injected feed faults (gate G6)
	$(TW) evaluate --submission submission.toml --start $(START) --end $(END) --data-dir $(DATA) --faults --out $(OUT)_faults

latency-curve: ## net P&L against added latency
	$(TW) latency-curve --submission submission.toml --start $(START) --end $(END) --data-dir $(DATA) --out results/latency_curve

memory:        ## gate G3 on day DAY
	$(TW) memory --submission submission.toml --day $(DAY) --data-dir $(DATA)

leakage:       ## gate G7 lookahead probe on START..END
	$(TW) leakage --submission submission.toml --start $(START) --end $(END) --data-dir $(DATA)

train:         ## your nightly retrain (train_cmd) on START..END
	$(TW) pipeline train --start $(START) --end $(END) --data-dir $(DATA)

features:      ## your features_cmd on START..END
	$(TW) pipeline features --start $(START) --end $(END) --data-dir $(DATA) --out results/features.parquet

retrain-time:  ## gate G4: time the retrain (official only in docker-retrain-time)
	$(TW) retrain-time -- $(TW) pipeline train --start $(START) --end $(END) --data-dir $(DATA)

paper:         ## real-time paper trading on the live feed for HOURS hours
	$(TW) paper --submission submission.toml --hours $(HOURS) --out results/paper

first-run:     ## first-week check on START..END: tests, speed factor, both baselines, leakage probe
	mkdir -p results/first_run
	$(PYTHON) -m pytest -q > results/first_run/tests.txt
	$(TW) benchmark > results/first_run/benchmark.json
	$(TW) evaluate --strategy strategies/flat.py:Flat --start $(START) --end $(END) --data-dir $(DATA) --out results/first_run/flat
	$(TW) evaluate --strategy strategies/imbalance.py:Imbalance --start $(START) --end $(END) --data-dir $(DATA) --out results/first_run/imbalance
	$(TW) leakage --submission submission.toml --start $(END) --end $(END) --data-dir $(DATA) > results/first_run/leakage.json

# ---- reference container (the official measurements) ----
docker-build:  ## build the reference image
	docker build -t $(IMAGE) .

docker-benchmark: ## speed factor inside the 1-CPU reference container
	docker run --rm --cpus=1 --memory=1g $(IMAGE) benchmark

docker-evaluate: ## evaluate inside the reference container (1 CPU; 6 GB because the replay holds a day in memory)
	mkdir -p results
	docker run --rm --cpus=1 --memory=6g -v "$$(cd "$(DATA)" && pwd)":/kit/data/parquet:ro -v "$(CURDIR)/results":/kit/results \
	  $(IMAGE) evaluate --submission submission.toml --start $(START) --end $(END) --out results/docker_eval

docker-memory: ## gate G3 inside the reference container
	docker run --rm --cpus=1 --memory=1g -v "$$(cd "$(DATA)" && pwd)":/kit/data/parquet:ro $(IMAGE) memory --submission submission.toml --day $(DAY)

docker-retrain-time: ## gate G4 inside the reference container (4 CPUs, 6 GB, no GPU)
	docker run --rm --cpus=4 --memory=6g -v "$$(cd "$(DATA)" && pwd)":/kit/data/parquet:ro $(IMAGE) \
	  retrain-time -- python -m tidewell pipeline train --start $(START) --end $(END)
