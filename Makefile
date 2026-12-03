.PHONY: test run
test:
	python3 -m unittest discover -v
run:
	@python3 server.py worker --port 9001 & w=$$!; trap 'kill $$w 2>/dev/null || true' EXIT INT TERM; python3 server.py gateway --port 8080 --workers http://127.0.0.1:9001
