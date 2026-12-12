Page\: `[Gear Icon] -> Dependencies`

The dependency page allows viewing of dependency information and the ability to initiate their installation. This is not something you will need to normally do, as dependencies are installed on an as-needed basis. If an Input, Output, Function, or other device you're adding has unmet dependencies, you will be prompted to install them when you attempt to install that device.

### Python Package Versions

A module's Python packages are installed without changing the versions of the packages Mycodo itself uses. A package the module lists by name only gets the version in install/constraints.txt if Mycodo's built-in modules use it, or else the newest version that works with Mycodo's packages. A package the module pins itself (for example `mypackage==1.0`) gets that version.

If a custom module needs a different version of one of Mycodo's packages, directly or through one of its own dependencies, its installation fails instead of replacing Mycodo's version, which could stop Mycodo from working. pip's error is in the dependency log (`[Gear Icon] -> Mycodo Logs`, then Dependency). To fix it, change the module to use a version that works with Mycodo's.
