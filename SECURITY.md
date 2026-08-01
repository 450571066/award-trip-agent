# Security

Please use GitHub's private security-advisory feature to report a vulnerability.
Do not include card numbers, account credentials, point balances, or real travel
plans in a public issue.

This project does not need bank credentials or an API key. It sends route and
date search fields to Flightpoints; bank names and point balances stay local.

Store personal defaults in `~/.config/award-trip-agent/config.json`, outside the
repository. Do not copy a real config file into a commit, issue, or bug report.
The tracked `config.example.json` must remain empty and contain no real preferences.
