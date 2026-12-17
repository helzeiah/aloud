/*
 * aloud.app's main executable.
 *
 * Embeds the CPython that ships inside the bundle (Contents/Resources/python)
 * and runs app.main IN THIS PROCESS. That is the whole point of a native
 * launcher instead of a shell script that spawns python:
 *
 *   - the process's main bundle is aloud.app, so Info.plist applies
 *     (LSUIElement, icon, bundle id, the Accessibility usage string);
 *   - TCC sees one stable code identity — Accessibility is granted to
 *     "aloud", not to whichever python binary happened to launch it;
 *   - Login Items, notifications and Now Playing all attribute to aloud;
 *   - the status item is placed normally. A script bundle that exec'd
 *     python left the NSStatusItem unplaced on macOS 26 (see CLAUDE.md),
 *     because the running image no longer belonged to the bundle.
 *
 * Bytecode writing is off: the bundle is code-signed, and a __pycache__
 * appearing inside it would break the resource seal (and with it the
 * Accessibility grant, which TCC ties to the signature).
 */

#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int fail(PyConfig *config, PyStatus status) {
    PyConfig_Clear(config);
    if (PyStatus_IsExit(status)) {
        return status.exitcode;
    }
    Py_ExitStatusException(status);   /* prints and exits */
    return 1;
}

int main(int argc, char *argv[]) {
    char exe[PATH_MAX], real[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || realpath(exe, real) == NULL) {
        fprintf(stderr, "aloud: cannot resolve executable path\n");
        return 1;
    }

    /* real = …/aloud.app/Contents/MacOS/aloud → contents = …/Contents */
    char contents[PATH_MAX];
    strlcpy(contents, real, sizeof contents);
    for (int i = 0; i < 2; i++) {
        char *slash = strrchr(contents, '/');
        if (slash == NULL) return 1;
        *slash = '\0';
    }

    char home[PATH_MAX], python[PATH_MAX], boot[PATH_MAX];
    snprintf(home, sizeof home, "%s/Resources/python", contents);
    snprintf(python, sizeof python, "%s/bin/python3", home);
    snprintf(boot, sizeof boot, "%s/Resources/boot.py", contents);

    PyStatus status;
    PyConfig config;
    PyConfig_InitPythonConfig(&config);

    /* Ignore PYTHONHOME / PYTHONPATH / PYTHONSTARTUP from the user's shell —
       a stray one would point us at an incompatible stdlib. */
    config.use_environment = 0;
    config.user_site_directory = 0;
    config.write_bytecode = 0;
    config.safe_path = 0;              /* boot.py's directory goes on sys.path */
    config.install_signal_handlers = 1;
    config.parse_argv = 0;             /* argv is ours, not python's options */

    status = PyConfig_SetBytesString(&config, &config.home, home);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesString(&config, &config.executable, python);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesString(&config, &config.program_name, python);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesString(&config, &config.run_filename, boot);
    if (PyStatus_Exception(status)) return fail(&config, status);
    status = PyConfig_SetBytesArgv(&config, argc, argv);
    if (PyStatus_Exception(status)) return fail(&config, status);

    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) return fail(&config, status);
    PyConfig_Clear(&config);

    return Py_RunMain();
}
