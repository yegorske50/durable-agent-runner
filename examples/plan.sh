#!/usr/bin/env bash
# Write a 3-step plan as seeds issues, in the repo you want the agent to work on.
# A plan is just a label; `sd dep add A B` means "A waits for B".
set -euo pipefail

sd init    # once per repo: creates .seeds/
ml init    # optional: lets steps hand lessons to each other through mulch

model=$(sd create --labels expense-cli --title "Expense data model" \
  --description "Add an Expense dataclass (amount, category, date) with validation." --json | jq -r .id)
store=$(sd create --labels expense-cli --title "JSON storage" \
  --description "Save and load expenses to expenses.json. Round-trip tests." --json | jq -r .id)
cli=$(sd create --labels expense-cli --title "Command line" \
  --description "add / list / total commands using the storage layer." --json | jq -r .id)
sd dep add "$store" "$model"
sd dep add "$cli" "$store"

git add .seeds .mulch .gitattributes && git commit -m "Plan: expense CLI" && git push
# then: dar plan run . expense-cli --wait
