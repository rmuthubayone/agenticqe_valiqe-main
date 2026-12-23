# Running VALIQE from a CI pipeline

A build server (Jenkins, GitHub Actions, Azure DevOps or any other) starts a run in VALIQE, waits for its verdict
and publishes the results as test results, without anyone's password.

## 1. Make an access token

Signed in to VALIQE: your menu › **Access tokens** › New token.

- **Project**: the one project the pipeline works in.
- **Permissions**: what the pipeline may do. Usually *Start runs and suite runs* (`exec.run`) and *View run
  results* (`exec.view`). You can only give permissions you hold yourself in that project; if you later lose
  one, the token loses it too.
- **Expires after**: 1 to 365 days.

The token is shown **once**: copy it into the build server's secret store (a Jenkins credential, a GitHub
Actions secret, an Azure DevOps secret variable). VALIQE keeps only a fingerprint of it. The list shows when each
token was last used; **Revoke** stops it at once. Making and revoking tokens are in the audit log.

A token works on the API only, in its own project. It never opens the portal's pages, your account, other tokens
or the platform administration screens.

## 2. The calls

Every call sends `Authorization: Bearer <token>`.

| Step | Call | Answer |
| --- | --- | --- |
| Start a run | `POST /api/run` with `{"app": "<application>", "env": "<environment>"}` | `{"jobs": ["<job id>", ...]}` |
| Start a suite run | `POST /api/suite-runs` with the suite's fields | `{"jobs": ["<job id>"]}` |
| Or: after a deployment | `POST /api/deploy-hook/<project>` (optional `{"schedule": "<name>"}`) | `{"started": [...], "jobs": {"<schedule>": ["<job id>"]}}` |
| Wait for the verdict | `GET /api/jobs/<job id>/wait?seconds=300` | `{"done": true, "verdict": "passed", "tests": {...}}` |
| Results as JUnit XML | `GET /api/jobs/<job id>/junit` | a JUnit XML file |

- **wait** answers as soon as the job ends, or after `seconds` (at most 300) with `"done": false`; call it again
  to keep waiting. `verdict` is `queued`, `running`, `passed`, `failed` or `cancelled`. Fail the pipeline unless
  it is `passed`.
- A run on an environment that needs approval answers **202** with `{"approval": "<id>"}` instead of jobs: the
  run starts once someone allowed to approve runs approves it (Execution › Approvals).
- The deploy webhook takes either the project's deploy token (Project › Schedules) or an access token holding
  *Start runs*; it starts the project's "after deploy" schedules.

## 3. A script every pipeline can call

Save as `valiqe-run.sh` next to the pipeline (needs `curl` and `jq`):

```sh
#!/bin/sh
# Usage: VALIQE_URL=... VALIQE_TOKEN=... valiqe-run.sh <application> <environment>
set -eu
auth="Authorization: Bearer $VALIQE_TOKEN"
job=$(curl -fsS -H "$auth" -H "Content-Type: application/json" \
        -d "{\"app\": \"$1\", \"env\": \"$2\"}" "$VALIQE_URL/api/run" | jq -r '.jobs[0]')
[ "$job" != "null" ] || { echo "the run waits for approval, or did not start"; exit 1; }
while :; do
  answer=$(curl -fsS -H "$auth" "$VALIQE_URL/api/jobs/$job/wait?seconds=300")
  [ "$(echo "$answer" | jq -r .done)" = "true" ] && break
done
curl -fsS -H "$auth" -o valiqe-results.xml "$VALIQE_URL/api/jobs/$job/junit"
echo "$answer" | jq .
[ "$(echo "$answer" | jq -r .verdict)" = "passed" ]
```

## 4. Jenkins (declarative pipeline)

```groovy
pipeline {
  agent any
  environment {
    VALIQE_URL   = 'https://valiqe.example.internal'
    VALIQE_TOKEN = credentials('valiqe-token')        // a "Secret text" credential
  }
  stages {
    stage('Regression') {
      steps { sh './valiqe-run.sh web-shop qa' }
    }
  }
  post {
    always { junit 'valiqe-results.xml' }
  }
}
```

## 5. GitHub Actions

```yaml
name: regression
on: [deployment_status, workflow_dispatch]
jobs:
  valiqe:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Run in VALIQE
        env:
          VALIQE_URL: https://valiqe.example.internal
          VALIQE_TOKEN: ${{ secrets.VALIQE_TOKEN }}
        run: ./valiqe-run.sh web-shop qa
      - name: Publish results
        if: always()
        uses: mikepenz/action-junit-report@v4
        with:
          report_paths: valiqe-results.xml
```

## 6. Azure DevOps

```yaml
trigger: none
pool:
  vmImage: ubuntu-latest
steps:
  - script: ./valiqe-run.sh web-shop qa
    displayName: Run in VALIQE
    env:
      VALIQE_URL: https://valiqe.example.internal
      VALIQE_TOKEN: $(VALIQE_TOKEN)                   # a secret pipeline variable
  - task: PublishTestResults@2
    condition: always()
    inputs:
      testResultsFormat: JUnit
      testResultsFiles: valiqe-results.xml
```

## 7. Good practice

- One token per pipeline, named after it, with the fewest permissions it needs and a short expiry.
- Revoke a token when a pipeline is retired or its secret may have leaked; make a new one and update the secret.
- VALIQE must be reachable from the build agents over HTTPS (Platform settings › server address and certificate).
