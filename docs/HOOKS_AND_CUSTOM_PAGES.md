# Python Hooks & Custom Wizard Pages

## Writing a Hooks Script

Configure `"hooks": { "script": "hooks/my_hooks.py" }` in your `packwrx.json` and subclass `PackWrxHooks`:

```python
from packwrx.engine.hooks import InstallContext, PackWrxHooks

class MyAppHooks(PackWrxHooks):
    def check_dependencies(self, ctx: InstallContext):
        return [
            {
                "id": "custom-check",
                "name": "Workspace writable",
                "satisfied": True,
                "detail": "User install directory is writable",
                "required": False,
            }
        ]

    def before_install(self, ctx: InstallContext) -> None:
        ctx.log("Preparing environment before extraction...")

    def after_extract(self, ctx: InstallContext) -> None:
        ctx.log(f"Extracted {len(ctx.installed_files)} files into {ctx.install_dir}")

    def after_install(self, ctx: InstallContext) -> None:
        # Access values entered on declarative JSON custom pages:
        telemetry = ctx.custom_values.get("enable_cli_alias", True)
        ctx.log(f"Post-install configuration complete (cli_alias={telemetry})")

    def before_uninstall(self, ctx: InstallContext) -> None:
        ctx.log("Cleaning up user configuration...")
```

## Declarative Custom Pages in JSON

Add `custom_pages` entries positioned `before_options`, `after_options`, or `before_install`:

```json
"custom_pages": [
  {
    "id": "workspace_prefs",
    "title": "Workspace Integration",
    "subtitle": "Configure developer environment defaults.",
    "position": "after_options",
    "fields": [
      {
        "id": "enable_cli_alias",
        "type": "checkbox",
        "label": "Register developer shell alias",
        "default": true
      },
      {
        "id": "default_profile",
        "type": "select",
        "label": "Default startup profile",
        "options": ["Standard", "Minimal"],
        "default": "Standard"
      }
    ]
  }
]
```

All collected field values are available inside hooks via `ctx.custom_values[field_id]`.
