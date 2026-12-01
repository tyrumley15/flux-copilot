# Put Flux Copilot online (free, about 10 minutes)

1. **Make the repo public** when you're happy with it: on GitHub, open the repo, go to
   Settings, then General, then Danger Zone, and choose "Change visibility". Streamlit's
   free tier can also deploy private repos.
2. Go to **share.streamlit.io** and sign in with your GitHub account.
3. Click **Create app**, choose "Deploy a public app from GitHub", then pick:
   - Repository: `<your-username>/flux-copilot`
   - Branch: `main`
   - Main file path: `app.py`
   - App URL: pick something short, e.g. `flux-copilot-ty`
4. Open **Advanced settings → Secrets** and paste:
   ```
   SEC_USER_AGENT = "Flux Copilot your-email@example.com"
   ```
   Decide on the API key: if you add `ANTHROPIC_API_KEY = "sk-ant-..."` here, **anyone with
   the link spends your credits**. Safer: leave it out. Visitors can then still use the
   flux table, chart and export, and you paste your key into the sidebar when you demo it
   live. Either way, set a monthly spend limit in the Anthropic console.
5. Click **Deploy**. The first build takes 2 to 3 minutes.
6. Put the link on your resume ("Projects" section) and LinkedIn (Featured section).
