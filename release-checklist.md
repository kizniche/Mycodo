### Pre-Release Checklist

Notes to keep track of the steps involved in making a new release.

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
- [ ] Optionally, a naive Mycodo system with code prior to the yet-to-be released version can be upgraded to master to test its ability to upgrade (useful if experimental database schema changes are being performed during the upgrade).
- [ ] Make GitHub Release
   - Tag version follows format "vMAJOR.MINOR.BUGFIX" (e.g. v8.0.3)
   - Release title is the same but without "v" (e.g. 8.0.3)
   - Description is copied from CHANGELOG.md
- [ ] Attempt an upgrade with a naive Mycodo at a release prior to the new release.
