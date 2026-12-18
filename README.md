# First Choice enquiry assistant

Reads new Facebook Page messages, works out the window cleaning price and Jack's next
working day near the customer (from CleanRound, read only), and emails Jack a reply
to copy and send. Nothing is sent to customers and nothing is changed in CleanRound.

- `leadbot/` the service (FastAPI)
- `tests/` run with `PYTHONPATH=. python tests/test_core.py` and `tests/test_webhook.py`
- `render.yaml` hosting on Render; all secrets are set in Render's Environment page
