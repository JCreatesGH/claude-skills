# Resubmitting after a rejection

The rule that saves the most time: **never create a new version or a new review submission.**
The rejected submission stays open in `UNRESOLVED_ISSUES` with its items, and you resubmit that
one. `asc_preflight.py` shows it as a WARN row ("a rejected submission is still open").

## The flow

1. **Fix the cause.**
   - Metadata or screenshots only: edit them in App Store Connect. No new build.
   - Binary: bump the build number (`CURRENT_PROJECT_VERSION`; a number that was ever
     uploaded cannot be reused), upload, wait for the build to process to `VALID`, and attach it
     to the same version. A build cannot be swapped while the version is in review.
2. **Version page: Update Review.** Open the app's version page in App Store Connect
   (`/apps/<app id>/distribution/ios/version/inflight` goes straight there; the Edit link on the
   submission page often does not navigate). Click **Update Review**. This flips the rejected
   item back to ready.
3. **Each rejected in-app purchase or subscription: Update Review** on its own page. Items that
   were rejected only "because the associated app was rejected" flip without any edit.
4. **Resubmit to App Review** on the submission.
5. **Reply in the Resolution Center** with what changed, specifically (the exact fix, where to
   see it, the tap path). For a 4.3(a), the enumerated user-facing differences
   ([differentiation-4-3a.md](differentiation-4-3a.md)).
6. **Confirm by reading back**: rerun `asc_preflight.py APP_ID`. The submission should read
   waiting for review, every item ready, and the intended build attached.

## Why the API cannot do it

The rejected submission is locked to the API: adding or removing items returns 409, and
setting it to submitted returns 409. The web flow above is the path that works. This skill's
scripts are read-only anyway; it only confirms the result.

## Special cases

- **Price-confirmation hold.** A reply alone does not requeue it. Do Update Review and Resubmit
  as above.
- **Kids Category 1.3 information request.** This is a question, not a rejection. Reply in the
  submission's Messages thread with direct yes or no answers on third-party analytics,
  third-party advertising, data shared with third parties and other data collected, each
  checked against the code. Do not resubmit and do not change the build.
- **A new first in-app purchase has to ride along.** The first in-app purchase or first
  subscription (any type) must be submitted with a version from the web UI. If the open submission cannot take it, cancel that submission,
  wait until it reads complete, then build a new draft submission with the version and the
  purchase. Only do this when the purchase genuinely has to go in now.
- **Several apps were rejected for the same reason** (4.3 especially): make one genuinely
  distinct, resubmit it, and wait for the verdict before the next; shelve any app that cannot be
  made distinct. A burst of still-similar resubmissions is what escalates.

## After approval

- Custom product page keywords and product page optimization tests can only be added once the
  app is live (both return 409 before the first release). An approved custom page version cannot
  be edited: create a new page version for changes.
- Record what was actually entered in App Store Connect (copy, notes, purchases, screenshots)
  so the next update starts from the approved state and does not undo a differentiator.
