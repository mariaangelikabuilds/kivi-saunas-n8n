# 00 Error handler

**Purpose.** Make sure no failure is silent. Every other workflow names this one as its
error workflow in its settings, so n8n runs it whenever any of them fails.

**Trigger.** n8n Error Trigger, with the failed execution's details.

**Steps.**
1. *Describe the failure*: workflow name, the node that failed, the error message and a
   link to the execution in the n8n editor.
2. *Log the failure*: one row in `integration_log` with `level = 'error'` and the whole
   error object in `payload`, so the logs can be searched later.
3. *Alert the team*: posts the one-line description to the team chat webhook.

**Writes.** `integration_log`, team chat.

**If it breaks.** The chat post retries 3 times and then carries on, so a chat outage
never hides the database log line. If the database itself is down, the n8n execution list
still has the failure.

**Tested by.** `tests/test_e2e.py`, section "00 Error handler": the mock CRM is switched to
return 503, the CRM sync is run, and the test checks the error row, the chat alert, and that
the sync cursor did not move.
