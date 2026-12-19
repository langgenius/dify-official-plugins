# GitHub

## Overview

GitHub is a web-based platform for version control and collaboration, primarily used for software development. As a tool in Dify, it provides users the ability to search repositories by keywords.

## Configuration

### 1. Apply for API Key or OAuth Access Token

Please apply for an [API Key](https://github.com/settings/personal-access-tokens) or [OAuth Access Token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/creating-a-personal-access-token).

### 2. Get GitHub tools from Plugin Marketplace

The GitHub tools can be found in the Plugin Marketplace. Please install it first.

### 3. Fill in the configuration in Dify

On the Dify navigation page, click `Tools > GitHub > Authorize` and fill in the API Key or OAuth Access Token.

![](./_assets/github_1.PNG)

#### Use a GitHub App instead

To act as a GitHub App rather than a person, leave `Access Tokens` empty and fill in:

- **GitHub App ID**: on the App's settings page.
- **GitHub App Installation ID**: the number at the end of the installation's settings URL.
- **GitHub App Private Key**: the whole content of the `.pem` file generated on the App's settings page.

The App can only reach what its installation was granted: creating reviews needs `Pull requests: Read and write`, for example.

### 4. Using the tool

You can use the GitHub tool in the following application types:

#### Chatflow / Workflow applications

Both Chatflow and Workflow applications support adding a GitHub tool node.

![](./_assets/github_2.PNG)

##### Inline review comments

`Create Pull Request Review` takes `Inline Comments` as an array. Write it as JSON, or switch the field to a variable and pick an `array[object]` one:

```json
[{ "path": "src/app.py", "line": 12, "body": "This can be `None`." }]
```

`path`, `line` and `body` are required. `side` is `RIGHT` by default; use `LEFT` for a deleted line. Set `start_line` to comment on a range. Every line must be part of the diff, or GitHub rejects the whole review; turn on `Move Comments Outside the Diff to the Body` when you cannot be sure of that, for example when a model wrote the comments. Set `Commit ID` to the commit you read, so line numbers still match if someone pushes meanwhile.

Its variables have the review's `url`. See [when GitHub refuses](#when-github-refuses) for what happens if it was not created.

##### Pull requests with many files

`Get Pull Request Files` returns one page, at most 100 files. Pass the result's `next_page` as `Page` to get the next one; it is `null` on the last page. Or turn on `All Pages` to get every file at once, up to the 3000 that GitHub lists.

`Get Pull Request Hunks` returns the same changes split into hunks, each with its file, its diff and the lines it spans. Put an Iteration node over `hunks` to look at one change at a time. `Exclude Files` leaves out files nobody wrote, and `Only Hunks That Add Lines` leaves out pure deletions:

```
*.lock
*-lock.json
__snapshots__
```

##### Results as variables

`Get Issues Linked to Pull Request` returns the issues that merging the pull request closes, with their text: what the change is meant to solve.

`Get Code Owners of Paths` returns the owners of files by the repository's CODEOWNERS, read at a commit the way GitHub does: whom to ask about a change. Give it the base commit of a pull request as `Ref`, so the change cannot name its own owners. With `Logins`, only those people count, and a rule that names none of them leaves a file to the rule before it.

`Get Commit Checks` returns the check runs and statuses of a commit, and whether CI passed: nothing failed, nothing is still running, and every check named in `Required Checks` ran and succeeded. A skipped check has not passed.

`Create Issue Comment` takes a `Marker`, such as an HTML comment in the body: when these credentials wrote a comment with it before, that comment is updated instead of another added, so a workflow can keep one comment current.

`Get Pull Request Detail`, `Get Pull Request Files`, `Get Pull Request Hunks`, `Get Issues Linked to Pull Request`, `Get Code Owners of Paths`, `Get Commit Checks` and `Get Pull Request Comments` also return their result as variables, so a workflow can use, for example, `pull.head.sha` without parsing text.

##### When GitHub refuses

`Get Pull Request Hunks` fails its node when GitHub refuses the request or cannot be reached, so the node's retries and error handling apply. The other six and `Create Pull Request Review` succeed all the same, and their variables `success` and `error` tell; turn on `Fail on Error` to fail the node instead.

#### Agent applications

Add the GitHub tool in the Agent application, then enter repository search instructions to call this tool.

![](./_assets/github_3.PNG)
