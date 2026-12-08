INVENTORY=infra/ansible/inventory.ini

.PHONY: test deploy analyze

test:
	cd app && go test -v -race ./...

deploy:
	ansible-playbook -i $(INVENTORY) infra/ansible/site.yml

load:
	k6 run --out csv=results_raw.csv scripts/load_k6.js

analyze:
	python3 scripts/analyze_results.py results_raw.csv
