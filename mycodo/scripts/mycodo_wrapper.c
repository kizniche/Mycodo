/*
 * mycodo_wrapper: lets the Mycodo web interface run a fixed set of
 * commands that need root (service restarts, backups, upgrades,
 * dependency installs).
 *
 * Commands are run directly with fixed argument lists, never through a
 * shell, and arguments are checked before use. Scripts are found next to
 * this program's real location, not from the path it was started with.
 */
#define _GNU_SOURCE
#include <libgen.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define BACKUP_DIR "/var/Mycodo-backups"
#define BACKUP_PREFIX "Mycodo-backup-"

/* Directory this program is in (mycodo/scripts), where its scripts are */
static char script_dir[PATH_MAX];

static int find_script_dir(void) {
  char exe[PATH_MAX];
  ssize_t len = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
  if (len <= 0) {
    return -1;
  }
  exe[len] = '\0';
  const char *dir = dirname(exe);
  if (snprintf(script_dir, sizeof(script_dir), "%s", dir) >= (int)sizeof(script_dir)) {
    return -1;
  }
  return 0;
}

/* Start with a clean environment, so the caller's variables can't change
   how the commands below behave when run as root. */
static void reset_environment(void) {
  clearenv();
  setenv("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", 1);
  setenv("HOME", "/root", 1);
  setenv("LANG", "C.UTF-8", 1);
}

/* Run a program with an argument list, without a shell, and wait for it */
static int run(char *const argv[]) {
  fflush(stdout);
  pid_t pid = fork();
  if (pid < 0) {
    perror("fork");
    return 1;
  }
  if (pid == 0) {
    execvp(argv[0], argv);
    perror(argv[0]);
    _exit(127);
  }
  int status;
  if (waitpid(pid, &status, 0) < 0) {
    return 1;
  }
  return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}

/* Run one of the scripts next to this program with up to two arguments */
static int run_script(const char *script, const char *arg1, const char *arg2) {
  char path[PATH_MAX];
  if (snprintf(path, sizeof(path), "%s/%s", script_dir, script) >= (int)sizeof(path)) {
    return 1;
  }
  char *argv[] = {"/bin/bash", path, (char *)arg1, (char *)arg2, NULL};
  return run(argv);
}

static int refuse(const char *what) {
  fprintf(stderr, "mycodo_wrapper: refused: %s\n", what);
  return 1;
}

/* Backup name: letters, digits, '.', '-', '_' only, and not "." or ".." */
static int is_safe_name(const char *name) {
  size_t len = strlen(name);
  if (len == 0 || len > 200 || strcmp(name, ".") == 0 || strcmp(name, "..") == 0) {
    return 0;
  }
  for (size_t i = 0; i < len; i++) {
    char c = name[i];
    if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
          c == '.' || c == '-' || c == '_')) {
      return 0;
    }
  }
  return 1;
}

static int is_directory(const char *path) {
  struct stat st;
  return stat(path, &st) == 0 && S_ISDIR(st.st_mode);
}

/* Path must be an existing backup directory directly inside BACKUP_DIR.
   Writes the resolved path to resolved (PATH_MAX bytes). */
static int is_backup_path(const char *path, char *resolved) {
  if (realpath(path, resolved) == NULL || !is_directory(resolved)) {
    return 0;
  }
  const char *prefix = BACKUP_DIR "/" BACKUP_PREFIX;
  size_t prefix_len = strlen(prefix);
  return strncmp(resolved, prefix, prefix_len) == 0 &&
         strchr(resolved + prefix_len, '/') == NULL &&
         is_safe_name(resolved + strlen(BACKUP_DIR "/"));
}

/* Version: digits and dots only */
static int is_version(const char *version) {
  size_t len = strlen(version);
  if (len == 0 || len > 20) {
    return 0;
  }
  for (size_t i = 0; i < len; i++) {
    if (!((version[i] >= '0' && version[i] <= '9') || version[i] == '.')) {
      return 0;
    }
  }
  return 1;
}

static void usage(void) {
  printf("Mycodo Wrapper: A wrapper to allow the mycodo web interface\n");
  printf("                to perform superuser actions.\n\n");
  printf("Usage: mycodo_wrapper [command]\n\n");
  printf("Commands:\n");
  printf("   backup-create:              Create Mycodo backup\n");
  printf("   backup-delete [NAME]:       Delete Mycodo backup " BACKUP_DIR "/" BACKUP_PREFIX "[NAME]\n");
  printf("   backup-restore [DIRECTORY]: Restore Mycodo from backup [DIRECTORY]\n");
  printf("   daemon_restart:             Restart the mycodo daemon\n");
  printf("   daemon_start:               Start the mycodo daemon\n");
  printf("   daemon_stop:                Stop the mycodo daemon\n");
  printf("   delete_upload_dir:          Delete the directory uploads are saved to from the UI\n");
  printf("   disable_pigpiod:            Disable pigpiod\n");
  printf("   enable_pigpiod_disabled:    Set pigpiod to disabled sampling\n");
  printf("   enable_pigpiod_high:        Set pigpiod to high sampling\n");
  printf("   enable_pigpiod_low:         Set pigpiod to low sampling\n");
  printf("   frontend_reload:            Reload the mycodo frontend\n");
  printf("   frontend_restart:           Restart the mycodo frontend\n");
  printf("   influxdb_restart:           Restart influxdb\n");
  printf("   influxdb_restore_mycodo_db [PATH]: Restore influxdb database mycodo_db to mycodo_db_bak\n");
  printf("   influxdb_start:             Start influxdb\n");
  printf("   influxdb_stop:              Stop influxdb\n");
  printf("   initialize:                 Run the Mycodo initialization sequence\n");
  printf("   install_dependency [apt|internal|pip-pypi] [NAME]: Install a dependency\n");
  printf("   install_pigpiod:            Install pigpiod\n");
  printf("   restart:                    Restart the computer after a 10 second pause\n");
  printf("   shutdown:                   Shutdown the computer after a 10 second pause\n");
  printf("   uninstall_pigpiod:          Uninstall pigpiod\n");
  printf("   update_dependencies:        Install unmet dependencies and update installed dependencies\n");
  printf("   update_permissions:         Set the Mycodo file/folder permissions\n");
  printf("   upgrade_database:           Upgrade the database\n");
  printf("   upgrade-master:             Upgrade Mycodo to the development branch on github (UPGRADE_BRANCH in config.py)\n");
  printf("   upgrade-release-major [VERSION]: Upgrade Mycodo to the newest release of a major version (not newer than the installed one)\n");
  printf("   upgrade-release-wipe [VERSION]:  Refused: a new major version is a new install, not an upgrade\n");
}

/* Commands that map directly to an upgrade_commands.sh subcommand */
static const char *upgrade_command(const char *command) {
  static const char *map[][2] = {
    {"backup-create", "backup-create"},
    {"upgrade_database", "update-alembic"},
    {"initialize", "initialize"},
    {"update_dependencies", "update-dependencies"},
    {"update_permissions", "update-permissions"},
    {"install_pigpiod", "install-pigpiod"},
    {"disable_pigpiod", "disable-pigpiod"},
    {"enable_pigpiod_low", "enable-pigpiod-low"},
    {"enable_pigpiod_high", "enable-pigpiod-high"},
    {"enable_pigpiod_disabled", "enable-pigpiod-disabled"},
    {"uninstall_pigpiod", "uninstall-pigpiod"},
    {"upgrade-master", "upgrade-master"},
  };
  for (size_t i = 0; i < sizeof(map) / sizeof(map[0]); i++) {
    if (strcmp(command, map[i][0]) == 0) {
      return map[i][1];
    }
  }
  return NULL;
}

/* Commands that run "service <name> <action>" */
static int service_command(const char *command) {
  static const char *map[][3] = {
    {"daemon_restart", "mycodo", "restart"},
    {"daemon_start", "mycodo", "start"},
    {"daemon_stop", "mycodo", "stop"},
    {"frontend_reload", "mycodoflask", "reload"},
    {"frontend_restart", "mycodoflask", "restart"},
    {"influxdb_restart", "influxdb", "restart"},
    {"influxdb_start", "influxdb", "start"},
    {"influxdb_stop", "influxdb", "stop"},
  };
  for (size_t i = 0; i < sizeof(map) / sizeof(map[0]); i++) {
    if (strcmp(command, map[i][0]) == 0) {
      char *argv[] = {"service", (char *)map[i][1], (char *)map[i][2], NULL};
      run(argv);
      return 1;
    }
  }
  return 0;
}

int main(int argc, char *argv[]) {
  if (argc < 2) {
    usage();
    return 0;
  }

  if (setuid(0) != 0) {
    perror("setuid");
    return 1;
  }
  reset_environment();
  if (find_script_dir() != 0) {
    fprintf(stderr, "mycodo_wrapper: could not find the scripts directory\n");
    return 1;
  }

  const char *command = argv[1];
  const char *subcommand = upgrade_command(command);

  if (subcommand != NULL) {
    run_script("upgrade_commands.sh", subcommand, NULL);
  } else if (service_command(command)) {
    /* Done in service_command() */
  } else if (strcmp(command, "backup-delete") == 0 && argc > 2) {
    char path[PATH_MAX];
    if (!is_safe_name(argv[2])) {
      return refuse("backup name");
    }
    if (snprintf(path, sizeof(path), "%s/%s%s", BACKUP_DIR, BACKUP_PREFIX, argv[2]) >= (int)sizeof(path) ||
        !is_directory(path)) {
      return refuse("backup not found");
    }
    char *rm_argv[] = {"rm", "-rf", "--", path, NULL};
    run(rm_argv);
  } else if (strcmp(command, "backup-restore") == 0 && argc > 2) {
    char resolved[PATH_MAX];
    if (!is_backup_path(argv[2], resolved)) {
      return refuse("backup path");
    }
    run_script("upgrade_commands.sh", "backup-restore", resolved);
  } else if (strcmp(command, "restart") == 0 || strcmp(command, "shutdown") == 0) {
    char *sleep_argv[] = {"sleep", "10", NULL};
    run(sleep_argv);
    char *shutdown_argv[] = {"shutdown", "now", strcmp(command, "restart") == 0 ? "-r" : "-h", NULL};
    run(shutdown_argv);
  } else if (strcmp(command, "delete_upload_dir") == 0) {
    char *rm_argv[] = {"rm", "-rf", "--", "/opt/Mycodo/upload", NULL};
    run(rm_argv);
  } else if (strcmp(command, "influxdb_restore_mycodo_db") == 0 && argc > 2) {
    char resolved[PATH_MAX];
    if (realpath(argv[2], resolved) == NULL) {
      return refuse("restore path");
    }
    char *restore_argv[] = {"influxd", "restore", "-portable", "-db", "mycodo_db",
                            "-newdb", "mycodo_db_bak", resolved, NULL};
    run(restore_argv);
  } else if (strcmp(command, "install_dependency") == 0 && argc == 4) {
    const char *type = argv[2];
    const char *name = argv[3];
    if (strcmp(type, "pip-pypi") != 0 && strcmp(type, "apt") != 0 && strcmp(type, "internal") != 0) {
      return refuse("dependency type");
    }
    if (name[0] == '\0' || name[0] == '-') {
      return refuse("dependency name");
    }
    run_script("dependencies.sh", type, name);
  } else if ((strcmp(command, "upgrade-release-major") == 0 ||
              strcmp(command, "upgrade-release-wipe") == 0) && argc > 2) {
    if (!is_version(argv[2])) {
      return refuse("version");
    }
    run_script("upgrade_commands.sh", command, argv[2]);
  } else {
    usage();
    return 1;
  }

  return 0;
}
