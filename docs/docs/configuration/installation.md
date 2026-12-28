---
id: installation
title: Installation
---

Properties of this Frigate installation itself, independent of any user or role.

## Installation on an ordinary PC {#ordinary-pc}

Some products built on Frigate distinguish an installation that runs on an ordinary PC. That distinction is a property of the installation, set explicitly in the configuration, and it is never guessed from the hardware. It marks the installation owner as an ordinary owner; it does not grant or remove any rights by itself.

```yaml
installation:
  ordinary_pc: true
```

The property is currently recorded and exposed through the config API. Permission rules that depend on it are applied on the server.
