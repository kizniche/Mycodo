### Pre-Release Checklist

Notes to keep track of the steps involved in making a new release. These are for a release from master. For an 8.x fix release from 8.20.0 on, see "8.x fix release" below.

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
   - To look at the manual first: ```pip install -r docs/requirements.txt``` and ```mkdocs serve```.
- [ ] Optionally, upgrade a test install of the previous release to the development version (`[Gear Icon] -> Configure -> Diagnostics -> Set to Upgrade to the Development Version`), to test the upgrade before releasing (useful when the database schema changes).
- [ ] Make GitHub Release
   - Tag version follows format "vMAJOR.MINOR.BUGFIX" (e.g. v8.0.3)
   - Release title is the same but without "v" (e.g. 8.0.3)
   - Description is copied from CHANGELOG.md
- [ ] Attempt an upgrade with a naive Mycodo at a release prior to the new release.

### 8.x fix release (8.20.N)

From 8.20.0 on, master is Mycodo 9, and 8.x fixes are released from the `8.x` branch.

- [ ] Merge the fixes into 8.x. Each pull request adds its line under "## 8.20.N (Unreleased)" in 8.x's CHANGELOG.md. A bug that's also on master gets its own pull request there (`git cherry-pick -x <commit>`).
- [ ] Check 8.x's dependencies: the latest Dependency audit run passed for 8.x (Actions -> Dependency audit, or run it), and Dependabot's pull requests into 8.x are merged or closed.
- [ ] On 8.x: set MYCODO_VERSION in mycodo/config.py and the version in README.rst, and replace "Unreleased" with the date. If modules or interface text changed, run generate_all.sh as above. Wait for CI.
- [ ] Test the upgrade: on an install of the previous 8.20.x, upgrade to the development version, which installs the 8.x branch.
- [ ] Release from 8.x: ```gh release create v8.20.N --target 8.x --title 8.20.N --notes-file notes.md```, with the changelog section in notes.md. Once Mycodo 9.0.0 is released, add `--latest=false`.
   - `--target 8.x`: a tag made on master would upgrade every 8.x install to Mycodo 9.
   - `--latest=false`: GitHub makes a new release Latest by default, and the install command installs the Latest release, which is Mycodo 9 from 9.0.0 on. Until then, the newest 8.20.x is Latest.
- [ ] Publish the manual: Deploy docs on the 8.x branch, version 8, title 8.x. Once Mycodo 9.0.0 is released, turn off "Open this version at https://kizniche.github.io/Mycodo/" (the workflow refuses it then).
- [ ] Upgrade an install of the previous release with the Upgrade button.
- [ ] Until Mycodo 9.0.0 is released, copy the release's changelog section into master's CHANGELOG.md with a pull request, since that's the copy people see on GitHub.

### Creating the 8.x branch (once, with 8.20.0)

The README, the manual and 8.20.0's web interface link to the 8.x branch, so it has to exist before the manual is published or the release is made.

- [ ] In the 8.20.0 release pull request, set `UPGRADE_BRANCH = '8.x'` in mycodo/config.py. Merge it.
- [ ] Right away, create the branch from that commit: ```git fetch origin && git push origin origin/master:refs/heads/8.x```. Protect it like master (Settings -> Rules).
- [ ] Publish the manual (Deploy docs on 8.x), then release 8.20.0 as Latest with the target set to 8.x, so the tag is on the branch's commit even if something merged into master meanwhile.
- [ ] Merge the pull request that adds 8.x's Dependabot entries and dependency audit (they need the branch). Then disable and enable the Dependency audit workflow once (Actions -> Dependency audit -> "..." menu), so GitHub emails its failed runs to you.
- [ ] On an 8.20.0 install, upgrade to the development version: it should install the 8.x branch.
- [ ] The first Mycodo 9 commit on master replaces mycodo/scripts/upgrade_install.sh with one that refuses to upgrade, changes nothing and writes 2 to .upgrade. Versions 7.10.0 to 8.19 run that file when they upgrade to master.
