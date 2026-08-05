BASH_SCRIPTS = bin/ask-bird bin/beakplay bin/nigelctl bin/nigel-voice bin/speak-pi bin/pool.sh

.PHONY: lint lint-bash lint-fast deploy-skills

lint: lint-bash

lint-bash:
	shellcheck -x --severity=style $(BASH_SCRIPTS)

lint-fast:
	shellcheck -x --severity=warning $(BASH_SCRIPTS)

# Deploy tiki skills to Dell Hermes (selective — only skills Nigel needs)
SKILLS_TO_DEPLOY = tiki-chatter tiki-canon cocktail-canon cocktail-library
deploy-skills:
	for skill in $(SKILLS_TO_DEPLOY); do \
		echo "  $${skill}..."; \
		rsync -az --delete \
			$(HOME)/.hermes/skills/side-hustles/$${skill}/ \
			nigel.local:/home/steve/.hermes/skills/side-hustles/$${skill}/; \
	done
	@echo "Skills deployed"
