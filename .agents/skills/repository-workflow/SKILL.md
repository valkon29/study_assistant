---
name: repository-workflow
description: Use this skill when making changes in this codebase. Start from the latest main branch, work in a dedicated Git worktree, and open a pull request into main when the task is complete.
---

# Repository workflow

1. Before starting each new task, sync with `origin/main`. If `main` is checked out in a clean worktree, update it there with `git pull --ff-only origin main`. If you cannot update local `main` with a fast-forward, run `git fetch origin` to refresh `origin/main`. Use the refreshed `origin/main` as the starting point.
2. Create a new branch and a dedicated Git worktree in a separate directory with `git worktree add -b <task-branch> <task-directory> origin/main`. Make all changes for the task in that worktree.
3. When the work is complete, run the relevant checks, commit the task changes, and push the branch. Open a pull request from that branch into `main` and share the link.
