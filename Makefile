.PHONY: run cluster test
run:
	python3 launch_cluster.py --workers 1
cluster:
	python3 launch_cluster.py --workers 3
test:
	python3 -m unittest discover -v
