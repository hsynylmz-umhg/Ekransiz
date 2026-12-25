# Contributing

## Add a phone model

1. Copy `ekransiz/profiles/redmi-9t-lime.json` to `<model>-<codename>.json` and change `id`, `name`, `codename`, `screen` and `steps`. Set `grid` to `null`, `targets` to `{}` and `status` to `unverified`.
2. On a working phone, run the rehearsal in the README with `--profile <id>`.
3. Run `ekransiz --profile <id> export` and put the result in the profile file.
4. Set `status` to `verified` only after `dots` passes and `unlock` succeeds 5 times in a row, starting with the screen off and USB debugging off.
5. In the pull request, state the Android and MIUI (or other skin) version, the language, and the host OS.

Never include a pattern, a USB serial number or a screenshot with personal content.

## Code

```bash
python -m unittest
```

- Standard library only.
- Do not edit `ekransiz/_vendor`. Send fixes for it upstream, then update the copy and the commit in the README.
- The three-attempt cap, the single attempt per run, and the pattern-secrecy rules are not configurable. Pull requests that weaken them will be declined.
