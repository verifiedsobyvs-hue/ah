# Building the Windows installer

The installer is built by GitHub, because a Windows installer has to be built on Windows.

1. Create a GitHub account if you have none, then a new **public** repository (for example `alpha-harness`). It must be public: the installer downloads the app from the repository's release without signing in. Never put your BRAIN email or password in it; the app stores those on your computer only.
2. Upload this whole folder to it (GitHub Desktop, or `git push`). Keep the `.github` folder.
3. In the repository: **Actions** tab > **windows-installer** > **Run workflow** > type a version such as `2026.12.21`.
4. After about 15 minutes, open the repository's **Releases** page and download `AlphaHarness-windows-x64-setup.exe`.
5. Run it. Windows says it does not recognise the app (it is unsigned): **More info** > **Run anyway**. The first start downloads Python and the app (about 330 MB), then opens in its own window.

Notes
- A private repository will not work, because the first-start download is not signed in. If you need it private, the installer would have to bundle everything instead; ask me.
- Your data lives in `%LOCALAPPDATA%\AlphaHarness`. Installing a newer build keeps it.
- To ship an update, run the workflow again with a new version.
