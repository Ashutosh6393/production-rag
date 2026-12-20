# Private staging check

The local staging copy is running. Its API and web screen listen only on this computer. It uses a separate PostgreSQL database, Qdrant search index, Redis work queue, and file directory. The existing Talk to Doc app stayed running during setup.

| Component | Local staging address or location |
| --- | --- |
| Web screen | `http://localhost:18501` |
| API | `http://127.0.0.1:18000` |
| Database | `127.0.0.1:55441`, database `prod_rag_staging` |
| Search index | `127.0.0.1:6335`, collection `prod_rag_staging` |
| Work queue | `127.0.0.1:56391` |
| Private uploaded files, runtime settings, and logs | `.local/staging/` |

The staging API reported the database, search index, and queue ready. It returned HTTP 401 when asked for user details without a sign-in. The staging workspace has the two existing Auth0 identities, one admin and one member. No existing documents or document grants were copied into it.

## What passed

A separate test instance used staging storage and the real staging worker. It supplied two test identities to exercise the app's role and file rules. The running staging server still requires Auth0 sign-in.

1. The admin uploaded a fictional workshop policy. The background worker finished indexing it.
2. The member could only open it after the admin granted read access.
3. The member asked which locker held the Pebble Harbor labels. The answer gave `PR-4827` and cited the uploaded file.
4. The admin removed read access. The member could no longer open the file. Workspace chat returned no answer or sources.

The test archived the fictional file afterward. [Saved test results](../.local/staging/logs/access-smoke.json)

## Live two-account check

The real two-account check passed. Both accounts signed in through Auth0 after the staging callback was added. The admin uploaded `staging-workshop-labels.txt` and the file reached Ready. The member's list stayed empty until the admin granted READ access. [Auth0 guidance on exact callback URLs](https://support.auth0.com/center/s/article/Callback-URL-Mismatch-Error-Is-Not-in-the-List-of-Allowed-Callback-URLs)

The local services stopped partway through the check. Staging restarted with its saved data, and both users signed in again. The member asked which locker stores the workshop labels. Chat answered **Locker PR-4827** and cited `staging-workshop-labels.txt`. The admin then removed READ access. The member refreshed and saw no documents. The staging API returned HTTP 204 for the removal, and the database retained only the admin's grant.

## Sign-out check

Auth0 was missing the exact return URL that Streamlit sends on sign-out. Added `http://localhost:18501/oauth2callback` to the application's Allowed Logout URLs. The existing entries stayed in place. [Auth0 logout settings](https://auth0.com/docs/authenticate/login/logout/log-users-out-of-auth0#post_logout_redirect_uri-parameter)

Tested the member in regular Chrome and the admin in Incognito. Both used **Sign out** and returned to Talk to Doc at `http://localhost:18501/`. Both pages showed **Sign in**, confirming the app sessions had ended. This staging copy runs on the local computer.
