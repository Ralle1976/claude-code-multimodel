## Summary

Describe what this pull request changes and why.

## Linked Issue

Closes #<issue-number>

## Verification

- [ ] Tested locally with reproduction steps / relevant scripts
- [ ] Ran `node tests/run-all.mjs` (JS + Python suites green)
- [ ] Ran `python scripts/check_public_hygiene.py` with `0 findings`
- [ ] Ran `python scripts/check_history_hygiene.py --baseline scripts/hygiene_history_baseline.txt`
- [ ] Ran `python scripts/check_syntax.py` and `python scripts/check_markdown_links.py`

## Contributor Checklist

- [ ] Scope is focused on one issue and kept small
- [ ] All commits include a DCO sign-off (`git commit -s`)
- [ ] No secrets, `.env` files, absolute local paths, private IPs, or local agent artifacts were added
