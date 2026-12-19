# Python support for the GraphQL preview

Use a maintained CPython build for new applications. Python 3.14 is a good default for a new environment. In a notebook or another running event loop, use `await acsys.run_client_async(main)`. On Python 3.14 and later, `acsys.run_client(main)` is for synchronous scripts.

## Compatibility targets (December 2026)

| CPython | ACSys plan | Interpreter maintenance |
| --- | --- | --- |
| 3.14, 3.15 | Test both bugfix branches, including the newest stable release. | Upstream bug fixes and security fixes. |
| 3.11 through 3.13 | Keep testing each minor while upstream provides security fixes. | Choose a maintained build. Distribution packages can retire earlier than upstream. |
| 3.10 | Keep a compatibility job for existing users during the preview. Migrate when possible. | Upstream support ended October 1, 2026. Do not assume vendor coverage. |
| 3.9.21 and later 3.9 patches | Test the exact package minimum for existing enterprise Linux deployments. Do not pin production hosts to an old patch. | Upstream support ended October 31, 2025. Use only a maintained vendor build. |

The [package minimum](../pyproject.toml) determines whether pip can install ACSys. The [CI matrix](../.github/workflows/python-package.yml) tests specific Linux interpreters, not every patch, vendor RPM, environment manager or optional service. Passing tests do not extend security support for Python or third-party dependencies.

## Enterprise Linux

[Red Hat's Application Streams lifecycle](https://access.redhat.com/support/policy/updates/rhel-app-streams-life-cycle) lists **Python 3.9** as a full-life stream for RHEL 9, not Python 3.10. Other streams have separate retirement dates. That policy does not cover arbitrary Python installations from uv, Conda or source.

[AlmaLinux's lifecycle](https://wiki.almalinux.org/FAQ) lists 2032 for AlmaLinux 9, not for every Python package. Each minor release is superseded by the next. Check the installed package source and current vendor errata with your site administrator. Keep the OS updated and use isolated environments rather than replacing the system interpreter.

## Release policy

- Review [CPython release status](https://devguide.python.org/versions/) at each release candidate and after the annual Python feature release. Add the new stable minor to CI and require a successful install and test run before claiming compatibility. Prereleases are evaluation targets only.
- Revisit an upstream EOL minor when dependency support changes or the deployment need ends. Record the affected platform and migration path before retiring an exception. Do not hold back security fixes solely to keep an old interpreter working.
- Announce planned removals in release notes before raising the minimum. Update `requires-python`, CI, the README and this table together. Do not imply a gap in support by silently dropping an intermediate minor from CI.
