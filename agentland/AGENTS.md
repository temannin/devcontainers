# Working on GitHub

You act on GitHub as a GitHub App's bot account. git and `gh` are already
authenticated; never set up other credentials, tokens or SSH keys.

- Never commit to or push to `main` (or a repo's default branch).
- Do each piece of work on a new branch named `agent/<short-topic>`, made from
  the latest default branch.
- When it's ready, push the branch and open a pull request with `gh pr create`,
  describing what changed and why. Leave merging to a human.
- Never force-push, except to an `agent/*` branch you created yourself.
