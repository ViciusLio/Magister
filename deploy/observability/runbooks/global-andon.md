# Runbook: MagisterGlobalAndonPulled (page)

**What it means.** A person pulled the line-wide Andon (`POST /andon`). Every live run stops at its
next check and no run advances or starts a model call until the Andon is released. The page does
not mean a fault: it means the whole line is stopped and someone must own the decision to restart it.

**First checks (5 minutes).**
1. Who and why? The Control Room Andon banner and the control chain record the person and the reason (`andon.pulled`, `scope: global`). Ask that person first.
2. Is it deliberate? A planned stop (maintenance, a bad output found, a suspected leak) needs no action but acknowledgement.
3. Look for a cause still active: automatic Andon pulls on the dashboard ("Andon pulls by reason"), model-call errors, spend spike, audit verification failures (if that page is also firing, handle it first).
4. Check the runs: which are stopped, which wait at a gate. Stopped runs keep their state; nothing is lost by waiting.

**Who decides.** Releasing the global Andon (`POST /andon/release`) is a **manager or architect** decision, taken by someone other than the person who needs the line back if the cause was an agent output. Do not release to silence the page. If the cause is unknown, keep it pulled and escalate to the architect.

**Closing.** The alert clears on release. Record why the line was stopped and why it was restarted. If the cause was a missing control, open an ADR.
