# Web development

For plugin and MCP catalog OAuth in split-port development, start the API with
the Vite URL as its public base and leave `VITE_API_URL` unset for the web app:

```sh
BRAIN_PUBLIC_BASE_URL=http://localhost:5173 make dev-api
make dev-web
```

Open `http://localhost:5173`. Register the redirect URI shown in the connector
settings with your provider. For example, Google uses
`http://localhost:5173/api/v1/plugins/google/oauth/callback`.

Vite forwards API requests and OAuth callbacks to port 8000. If you're using an
API-port callback instead, visit the web app with the same hostname as the
callback so the browser sends the binding cookie. `localhost` and `127.0.0.1`
are different hostnames for cookies.
