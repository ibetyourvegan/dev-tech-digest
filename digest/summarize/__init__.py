"""The summarize step: turn pending videos into short summaries with the Gemini free tier.

Files, in the order a run uses them:
- budget.py   our own daily ceiling, carried from one run to the next through status.json
- step.py     goes through the pending videos, calls the model, handles every kind of failure
- prompt.py   what we tell the model and the JSON shape we want back
- gemini.py   the small HTTP client that sends the request and classifies errors
- daily.py    the optional daily brief (daily.json) for the newest UTC publish day with at least
              two summaries
"""
