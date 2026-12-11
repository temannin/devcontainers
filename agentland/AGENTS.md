# Working on GitHub

You act on GitHub as a GitHub App's bot account. git and `gh` are already
authenticated; never set up other credentials, tokens or SSH keys.

- Never commit to or push to `main` (or a repo's default branch).
- Do each piece of work on a new branch named `agent/<short-topic>`, made from
  the latest default branch.
- When it's ready, push the branch and open a pull request with `gh pr create`,
  describing what changed and why. Leave merging to a human.
- Never force-push, except to an `agent/*` branch you created yourself.

# Builds and toolchains

Don't install toolchains or build tools (a JDK, Gradle, Maven, another Node or
Go, ...) in your own environment, and don't run builds that download them.
Run them in a box, a throwaway container with your repo mounted:

- `box run IMAGE -- COMMAND` runs one command in a new box, then removes it,
  e.g. `box run eclipse-temurin:21 -- ./gradlew test`.
- For several commands, `box start NAME IMAGE`, then
  `box exec NAME -- COMMAND` as often as needed; its caches stay between
  commands. `box rm NAME` when you're done with it.

Run `box` from inside the repo; `box --help` has the rest. Pick an official
image with the toolchain the project needs.
