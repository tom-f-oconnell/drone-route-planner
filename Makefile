PY ?= python3
.PHONY: example test

example:   ## the worked example of docs/planner.md: foothills to Horse Flats, California, to out/route/index.html (about 8 minutes, 8 GB)
	$(PY) -m routeplan 34.206,-118.130 34.342,-118.009 --title "Foothills to Horse Flats" --names Foothills "Horse Flats" --lowest 70 --rather high --find-wires route --short
test:
	$(PY) -m pytest -q
