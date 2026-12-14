# data branch

This branch is the app's memory. The "Digest" workflow on `main` writes `videos.json`,
`status.json` and `daily.json` here after every run that changed them, then publishes them
with the page. A run that changed nothing makes no commit. Code lives on `main`.
