"""Built-in plugins: manifests, the tool registry, connections and the token vault.

A plugin declares its services and tools in a JSON manifest under
`manifests/`. Every plugin is off until an owner or admin enables it for a
workspace, and each service inside it is switched on separately. Tools carry a
risk class; anything other than `read` goes through the staged-action
approval queue.
"""
