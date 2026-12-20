# Try Tamtree in Codespaces

Tamtree is starting in the background. It takes a minute or two the first time.

1. Open the **Ports** tab and click the globe next to **Tamtree (8000)**.
2. Go to `/register` and create your account. The first account owns the
   instance.
3. Go to **Library → Templates**, install **Onboarding router** (it needs no
   AI model) and click **Plan run**.

To use AI steps, add a model under **Set up → Models** with your provider's API
key.

Useful commands, from `~/try/tamtree/deploy/docker`:

```sh
docker compose ps               # is everything healthy?
docker compose logs -f tamtree  # follow the app's logs
```

This Codespace runs the published release. To work on Tamtree's own code, see
[CONTRIBUTING.md](../../CONTRIBUTING.md).
