.PHONY: test run
test:
	python3 -m unittest discover -v
run:
	@python3 server.py worker --port 9001 & w=$$!; trap 'kill $$w 2>/dev/null || true' EXIT INT TERM; python3 server.py gateway --port 8080 --workers http://127.0.0.1:9001

.PHONY: quorum-up quorum-down quorum-test
quorum-up:
	docker compose up -d --build
quorum-down:
	docker compose down
quorum-test:
	python3 quorum_integration.py --url http://127.0.0.1:$${POKERDS_PORT:-8080} --disposable-cluster

.PHONY: cluster
cluster:
	python3 launch_cluster.py

.PHONY: hosted-up hosted-down hosted-logs hosted-status
HOSTED = docker compose --env-file .env.hosted -f compose.yaml -f compose.hosted.yaml
hosted-up:
	$(HOSTED) up -d --build
hosted-down:
	$(HOSTED) down
hosted-logs:
	$(HOSTED) logs -f --tail=80
hosted-status:
	$(HOSTED) ps
