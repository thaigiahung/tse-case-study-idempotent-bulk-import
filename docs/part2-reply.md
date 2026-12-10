**Re: MIG-2318: what happens if the welcome email call fails**

Hi all,

Good questions. To be upfront: the import service I built doesn't call the notification service yet, so these answers are about how it would behave once that call is added.

**If the call fails, what does our tool get back?**

The same as if nothing went wrong. The batch response is the usual 207, and that client's result is `created` (201) with its new id. The call would only happen after the whole batch is saved, and a failure there won't change your results. If we reported the record as failed, your tool would retry a client that is actually fine.

**Will the notification be lost?**

With a simple "save the client, then call the service" setup, yes, it can be. If the call fails, or our server restarts at the wrong moment, nothing remembers that the email still has to go out. Rerunning the batch won't fix it either: the client already exists by then, so we don't create it again and the call never happens.

**What happens when we rerun the batch?**

Clients we already have come back as `existed` (200) with the same id as before, so you won't get duplicates. If what you send differs from what we have, the result is `failed` with code `conflict` (409), and we leave the saved client alone. We only make the welcome email call for clients created for the first time, for example ones that failed in the earlier run. A rerun never triggers a second call for a client we already have.

Thanks,
Hung
