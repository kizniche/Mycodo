### Pre-Release Checklist

Notes to keep track of the steps involved in making a new release. These are for a release from the default branch (master). For a fix release of an older major version, see "Fix release of an older major version" below.

The steps up to the version numbers are still Mycodo 8's. They're written anew before 9.0.0 is released.

- [ ] Check that the IP address in /opt/Mycodo/mycodo/scripts/generate_manual_api.sh (or the API_SERV_IP environment variable) is accessible and is the latest yet-to-be released version of Mycodo.
- [ ] Ensure the virtualenv exists with ```sudo /opt/Mycodo/mycodo/scripts/upgrade_commands.sh setup-virtualenv-full```
- [ ] Update pip packages in virtualenv with ```/opt/Mycodo/env/bin/pip install -r /opt/Mycodo/docs/requirements.txt```
- [ ] Install the dependencies listed at the top of generate_manual_api.sh (Node.js 20.19 or newer)
- [ ] Activate the virtualenv with ```source /opt/Mycodo/env/bin/activate```
- [ ] Run ```sudo /bin/bash /opt/Mycodo/mycodo/scripts/generate_all.sh```
   - Run it on a Mycodo install, not a plain clone: translatable text in widgets is only extracted from the widget templates the installer generates in mycodo/mycodo_flask/templates/user_templates. In a clone, generate them first with ```sudo /opt/Mycodo/mycodo/scripts/upgrade_commands.sh generate-widget-html```.
   - Generates Input/Output/Function/Widget/API manual pages in Mycodo/docs/, the translation template Mycodo/mycodo/mycodo_flask/translations/messages.pot.
- [ ] Verify the Input information was successfully inserted into the Mycodo Manuals.
- [ ] Commit and merge the new messages.pot. Weblate (https://translate.kylegabriel.com/projects/mycodo/) updates every language from it, and translators see the new strings.
- [ ] Before tagging, merge Weblate's open translation pull request so the release includes the latest translations.
    - Note: f-strings cannot be used with gettext() for translations, use format()
- [ ] Update config.py variables MYCODO_VERSION and ALEMBIC_VERSION (if applicable).
- [ ] Update version in README.rst
- [ ] Update version placeholder in .github/ISSUE_TEMPLATE/bug-report.yml
- [ ] Update CHANGELOG.md
   - Each pull request adds its lines under "## <next version> (Unreleased)" at the top as it's made, so the changes are already listed at release time.
   - At release, replace "Unreleased" with the date: "## 8.5.3 (2020-06-06)".
   - Section headers "### Bugfixes", "### Features", and "### Miscellaneous".
   - Changes as bullet list under each section header, with a link to the issue(s) and the pull request at the end of each short description.
- [ ] Commit changes and wait for the GitHub Actions CI to finish running pytests and verify all were successful.
- [ ] Publish the manual: on GitHub, Actions -> Deploy docs -> Run workflow, on the release's branch, with its major version (8 for 8.x), title (8.x) and "Open this version at https://kizniche.github.io/Mycodo/" on for the newest stable release. Then check that https://kizniche.github.io/Mycodo/ opens it.
   - Each major version has its own folder (https://kizniche.github.io/Mycodo/8/), and the workflow only replaces that folder. Don't use `mkdocs gh-deploy`: it replaces the whole site.
   - To look at the manual first: ```uv run python tools/manual_reference.py```, then ```pip install -r docs/requirements.txt``` and ```mkdocs serve```.
   - With the release of Mycodo 9.0.0: remove the section "Mycodo 9 Preview" and the sentence on the master branch from README.rst, remove tools/manual_theme and its line in mkdocs.yml (the banner that says it isn't released), and the warning at the top of docs/start/install.md.
- [ ] Optionally, upgrade a test install of the previous release to the development version (`[Gear Icon] -> Configure -> Diagnostics -> Set to Upgrade to the Development Version`), to test the upgrade before releasing (useful when the database schema changes).
- [ ] Make GitHub Release
   - Tag version follows format "vMAJOR.MINOR.BUGFIX" (e.g. v8.0.3)
   - Release title is the same but without "v" (e.g. 8.0.3)
   - Description is copied from CHANGELOG.md
- [ ] Attempt an upgrade with a naive Mycodo at a release prior to the new release.

### Fix release of an older major version

Once the default branch moves on to the next major version, the older major version gets its own `N.x` branch, where N is its major version (8.x for Mycodo 8), and its fixes are released from there. See "Creating a version branch" below.

- [ ] Merge the fixes into N.x. Each pull request adds its line under "## N.M.P (Unreleased)" in N.x's CHANGELOG.md. A bug that's also on the default branch gets its own pull request there (`git cherry-pick -x <commit>`).
- [ ] Check N.x's dependencies: the latest Dependency audit run passed for N.x (Actions -> Dependency audit, or run it), and Dependabot's pull requests into N.x are merged or closed.
- [ ] On N.x: set MYCODO_VERSION in mycodo/config.py, the version in README.rst and the version placeholder in .github/ISSUE_TEMPLATE/bug-report.yml, and replace "Unreleased" with the date. If modules or interface text changed, run generate_all.sh as above. Wait for CI.
- [ ] Test the upgrade: on an install of the previous N.x release, upgrade to the development version, which installs the N.x branch.
- [ ] Release from N.x: ```gh release create vN.M.P --target N.x --title N.M.P --notes-file notes.md```, with the changelog section in notes.md. Once the next major version is released, add `--latest=false`.
   - `--target N.x`: a tag made on the default branch would upgrade every N.x install to the next major version.
   - `--latest=false`: GitHub makes a new release Latest by default, and the install command installs the Latest release, which has to be the newest major version once it's released. Until then, the newest N.x release is Latest.
- [ ] Publish the manual: Deploy docs on the N.x branch, version N, title N.x. Once the next major version is released, turn off "Open this version at https://kizniche.github.io/Mycodo/" (the workflow refuses it then).
- [ ] Upgrade an install of the previous release with the Upgrade button.
- [ ] Until the next major version is released, update the default branch with a pull request, since that's what people see on GitHub: copy the release's changelog section into CHANGELOG.md, and set the version in README.rst and the version placeholder in .github/ISSUE_TEMPLATE/bug-report.yml.

### Creating a version branch (once per major version)

When the default branch moves on to the next major version, the current major version gets its `N.x` branch for fixes (8.x was created with 8.20.0). The README, the manual and the web interface of its last release from the default branch link to that branch, so it has to exist before the manual is published or the release is made.

- [ ] In that release's pull request, set `UPGRADE_BRANCH = 'N.x'` in mycodo/config.py. Merge it.
- [ ] Right away, create the branch from that commit: ```git fetch origin && git push origin origin/master:refs/heads/N.x```. Protect it like the default branch (Settings -> Rules).
- [ ] Publish the manual (Deploy docs on N.x), then make the release as Latest with the target set to N.x, so the tag is on the branch's commit even if something merged into the default branch meanwhile.
- [ ] On the default branch, add N.x to .github/dependabot.yml and to the Dependency audit's branches in .github/workflows/audit.yml (they need the branch to exist). Then disable and enable the Dependency audit workflow once (Actions -> Dependency audit -> "..." menu), so GitHub emails its failed runs to you.
- [ ] On an install of that release, upgrade to the development version: it should install the N.x branch.
- [ ] The first commit of the next major version on the default branch replaces mycodo/scripts/upgrade_install.sh with one that refuses to upgrade, changes nothing and writes 2 to .upgrade. Installs older than that release still upgrade to the default branch when they upgrade to the development version, and run that file. Every release of the new major version keeps that file: older installs that upgrade to one of its releases run it too.
