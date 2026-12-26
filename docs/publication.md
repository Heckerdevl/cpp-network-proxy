# Independent publication plan

The current working directory is inside another Git repository. Keep that repository and the original Python project separate from publication.

1. Review the [exact relative file list](publication-files.txt), including the intentionally redacted sample log and the empty placeholder for the runtime log directory. Confirm project ownership, the intended GitHub owner and visibility, and whether to add a license. No license is selected here.
2. After authorization, create a fresh directory outside the current parent repository. Copy only those listed files, preserving paths. Reject unexpected files, links and missing paths. Leave all local builds, tool archives, credentials, runtime logs, scratch measurements and Git metadata behind.
3. Compare the copied files with the manifest, repeat the content scan and verify the documented build and tests from that clean directory. Review any changes again before publication.
4. Only with separate approval, initialize the independent directory and confirm its repository root is that exact directory. Review the initial change list against the manifest before committing. Never use the parent repository as the publication source for history or remotes.
5. After approval to publish, use a new empty GitHub repository. Review the first hosted Linux, Windows and Docker jobs. Treat failed or unexecuted jobs as pending verification. Require passing checks before merging subsequent changes.

The workflow uses a read-only repository token with checkout credential persistence disabled. It has no deployment steps, image uploads or secrets requirement. The local Windows tools and actionlint are verification aids and are excluded from publication.
