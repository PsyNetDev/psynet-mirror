Fixed a Playwright test-harness race in stacked timeline hold tests where clearing a hold between silencing the safety poll and reading its wake token left the wake token unset.
