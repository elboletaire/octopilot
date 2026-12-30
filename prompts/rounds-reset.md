{{WHO}} granted you another {{MAX}} review rounds{{WHY}}. Your count is back to 0/{{MAX}},
and the cap no longer stops you. Carry on your loop from the claim-round step:

```
A="${OCTOPILOT_DIR:-$HOME/src/octopilot}/scan.sh"
$A claim-round "{{KEY}}"
```

Your earlier `capped` report no longer counts. Report as before when you stop.
