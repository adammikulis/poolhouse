/* The `sandbox-exec` of a fenced test run (macOS), compiled by the launcher for one session (`isolation.test_nest`).
 *
 * macOS cannot apply a sandbox inside a sandbox, so a test that applies Seatbelt itself could only run outside the run's fence. The fence
 * lets this one program, at this one path, start outside it (`(with no-sandbox)`), and it does one thing: it applies the profile it was asked
 * for with every refusal of the fence written after it, where the last rule wins, and runs the command under that. What it starts is never
 * allowed more than the fence allows.
 *
 * Whoever calls it is code the fence confines, so everything it is given is hostile. The profile is not passed on as text: it is read by the
 * strict reader below, which knows the few forms the profiles use and refuses every other, and is written out again from what was read. So
 * nothing in it can redefine `deny`, leave a comment or a string open over the fence's rules, or ask for a program to start with no sandbox,
 * but for this program itself, which applies the fence again. A rule on one operation beats a later rule on its family (checked on 26.6:
 * `(allow file-write-create ...)` outlives a later `(deny file-write* ...)`), so each file operation the profile names is refused again by
 * its own name; the fence names each operation on processes itself. No other program may a profile start outside the fence. The paths and
 * the fence's rules are compiled in: where it is run from, its arguments and its environment change neither.
 *
 * Compiled with `-include rules.h`, which defines SELF (this program's path), ROOT and TEMP (the folders a profile file may be read from,
 * the run's own and its temporary one), PREDICATE (below), FOLDER (its own folder), FENCE (the rules written after every profile), and
 * READS, WRITES and LOOKS (the filters of its refusals to read, to write and to look at a file), each a char array ending in NUL.
 *
 * `--system-log` is the one other thing it does: `log stream` refuses to run in any sandbox, so it is started outside the fence, with no
 * word and no variable of the caller's, reading the refusals PREDICATE names, which tests of a sandbox read.
 *
 * Outside the sandbox this program holds what its caller left it. A caller that left it an exception port would be sent its task port when it
 * faulted, a hardened program too (checked on 26.6), so the fence refuses every way of leaving one (`mach-task-exception-port-set` and the
 * calls of `test_fence.refusals`) and this program drops its own first. A caller that traces it can only let it run, step it or end it: the
 * kernel refuses to move it (`ENOTSUP`), and it ends at once when it finds itself traced.
 */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <mach/mach.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <unistd.h>

#define APPLY "/usr/bin/sandbox-exec"
#define MOST_PROFILE (4u << 20)
#define MOST_NODES 400000
#define MOST_DEPTH 64
#define MOST_NAMED 8192
#define MOST_ARGUMENT (200u << 10)

enum kind { LIST, SYMBOL, STRING, REGEX };

struct node {
    enum kind kind;
    const char *text;
    size_t length;
    struct node *first, *next;
};

static struct node nodes[MOST_NODES];
static size_t used;

/* The operations the rules of the profile name. */
static const struct node *named[MOST_NAMED];
static const struct node *refusing[MOST_NAMED];   /* the profile's own `(deny network...)` forms, written again after the fence */
static size_t refusals;
static size_t names;

static void refuse(const char *why) {
    fprintf(stderr, "poolhouse nested sandbox: %s\n", why);
    _exit(65);
}

static void fail(const char *what) {
    fprintf(stderr, "poolhouse nested sandbox: %s: %s\n", what, strerror(errno));
    _exit(71);
}

/* Reading. Only these characters mean anything outside a string: spaces, parentheses, a comment to the end of its line, a string, a regular
 * expression literal `#"..."` and the characters of a name or a number. */

static int space(unsigned char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r'; }

static int of_a_name(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || (c && strchr("*-_?!+/.<>=", c) != NULL);
}

static const char *blank(const char *at, const char *end) {
    while (at < end) {
        if (space((unsigned char)*at)) {
            at++;
        } else if (*at == ';') {
            while (at < end && *at != '\n') at++;
        } else {
            break;
        }
    }
    return at;
}

/* The end of the string that opens at `at`: escapes are of a quote or a backslash alone. */
static const char *string_end(const char *at, const char *end) {
    for (at++; at < end; at++) {
        unsigned char c = (unsigned char)*at;
        if (c == '"') return at + 1;
        if (c < 0x20 || c == 0x7f) refuse("a string holds a control character");
        if (c == '\\') {
            if (at + 1 >= end || (at[1] != '"' && at[1] != '\\')) refuse("a string holds an escape that is not of a quote or a backslash");
            at++;
        }
    }
    refuse("a string does not end");
    return end;
}

/* The end of the literal `#"..."` that opens at `at`. A backslash keeps the character after it, which is never a quote: whether or not the
 * system reads the backslash as an escape, the literal ends at the same quote. */
static const char *regex_end(const char *at, const char *end) {
    for (at += 2; at < end; at++) {
        unsigned char c = (unsigned char)*at;
        if (c == '"') return at + 1;
        if (c < 0x20 || c == 0x7f) refuse("a regular expression holds a control character");
        if (c == '\\') {
            if (at + 1 >= end || at[1] == '"' || (unsigned char)at[1] < 0x20) refuse("a regular expression holds an escape of a quote");
            at++;
        }
    }
    refuse("a regular expression does not end");
    return end;
}

static struct node *made(enum kind kind, const char *text, size_t length) {
    if (used >= MOST_NODES) refuse("the profile is too long");
    struct node *node = &nodes[used++];
    node->kind = kind;
    node->text = text;
    node->length = length;
    node->first = node->next = NULL;
    return node;
}

static struct node *expression(const char **at, const char *end, int depth) {
    const char *here = blank(*at, end), *after;
    if (here >= end) refuse("the profile ends inside a form");
    if (*here == '(') {
        if (depth >= MOST_DEPTH) refuse("the profile is nested too deeply");
        struct node *list = made(LIST, here, 1), **last = &list->first;
        for (here = blank(here + 1, end); here < end && *here != ')'; here = blank(here, end)) {
            *last = expression(&here, end, depth + 1);
            last = &(*last)->next;
        }
        if (here >= end) refuse("a form does not end");
        *at = here + 1;
        return list;
    }
    enum kind kind = SYMBOL;
    if (*here == '"') {
        kind = STRING;
        after = string_end(here, end);
    } else if (*here == '#' && here + 1 < end && here[1] == '"') {
        kind = REGEX;
        after = regex_end(here, end);
    } else {
        for (after = here; after < end && of_a_name((unsigned char)*after); after++) {}
        if (after == here) refuse("the profile holds a character no profile here uses");
        if (after - here == 1 && *here == '.') refuse("the profile holds a dotted list");
    }
    if (after < end && kind == SYMBOL && !space((unsigned char)*after) && !strchr("();\"", *after))
        refuse("the profile holds a character no profile here uses");
    *at = after;
    return made(kind, here, (size_t)(after - here));
}

/* What is allowed. */

static int is(const struct node *node, const char *word) {
    return node && node->kind == SYMBOL && strlen(word) == node->length && memcmp(node->text, word, node->length) == 0;
}

static int among(const struct node *node, const char *const *words) {
    for (; *words; words++)
        if (is(node, *words)) return 1;
    return 0;
}

static int begins(const struct node *node, const char *start) {
    return node->length >= strlen(start) && memcmp(node->text, start, strlen(start)) == 0;
}

static const char *const FILTERS[] = {
    "subpath", "literal", "regex", "prefix", "path", "path-literal", "path-prefix", "path-regex", "mount-relative-subpath",
    "mount-relative-literal", "mount-relative-regex", "require-all", "require-any", "require-not", "require-entitlement",
    "entitlement-value", "global-name", "global-name-prefix", "global-name-regex", "local-name", "local-name-prefix", "local-name-regex",
    "xpc-service-name", "xpc-service-name-regex", "ipc-posix-name", "ipc-posix-name-prefix", "ipc-posix-name-regex", "ipc-sysv-key",
    "sysctl-name", "sysctl-name-prefix", "sysctl-name-regex", "preference-domain", "preference-domain-prefix", "preference-domain-regex",
    "iokit-user-client-class", "iokit-registry-entry-class", "iokit-property", "iokit-property-regex", "iokit-connection",
    "syscall-number", "socket-domain", "socket-type", "socket-protocol", "extension", "extension-class", "remote", "local", "from", "to",
    "ip", "ip4", "ip6", "tcp", "tcp4", "tcp6", "udp", "udp4", "udp6", "unix-socket", "control-name", "vnode-type", "file-mode",
    "signing-identifier", "target", "process-path", "process-name", "device-major", "device-minor", "device-conforms-to", "info-type",
    "notification-name", "appleevent-destination", "right-name", "string-append", "regex-quote", "kernel-mig-routine", NULL};

/* The words a filter takes. None is the name of an operation. */
static const char *const WORDS[] = {
    "self", "children", "same-sandbox", "others", "pgrp", "process-group", "REGULAR-FILE", "DIRECTORY", "BLOCK-DEVICE", "CHARACTER-DEVICE",
    "SYMLINK", "SOCKET", "FIFO", "TTY", "AF_UNIX", "AF_INET", "AF_INET6", "AF_SYSTEM", "AF_ROUTE", "SOCK_STREAM", "SOCK_DGRAM", "SOCK_RAW",
    "ip", "ip4", "ip6", "tcp", "tcp4", "tcp6", "udp", "udp4", "udp6", "unix-socket", NULL};

/* The families an operation's name starts with. No modifier of a rule starts with one. */
static const char *const OPERATIONS[] = {
    "default", "file", "mach", "network", "process", "signal", "sysctl", "ipc", "iokit", "user-preference", "system", "syscall", "pseudo",
    "appleevent", "lsopen",
    "job-creation", "nvram", "distributed-notification", "darwin-notification", "load-unix", "generic-issue", "authorization", "hid",
    "device", "socket", "necp", "privilege", "fs-", "boot-", "dynamic-code", "managed-preference", "storage-class", "qtn", "lazy-load",
    "persona", "csr", NULL};

static int numbered(const struct node *node, const char *start) {
    size_t at = strlen(start);
    if (node->kind != SYMBOL || node->length <= at || !begins(node, start)) return 0;
    for (; at < node->length; at++)
        if (node->text[at] < '0' || node->text[at] > '9') return 0;
    return 1;
}

/* A word a filter takes: one of WORDS, a number, a system call's number by name or a defined list of names. */
static int value(const struct node *node) {
    size_t at;
    if (node->kind != SYMBOL) return 0;
    if (among(node, WORDS) || numbered(node, "names-")) return 1;
    for (at = 0; at < node->length && node->text[at] >= '0' && node->text[at] <= '9'; at++) {}
    if (at == node->length) return 1;
    if (!begins(node, "SYS_")) return 0;
    for (at = 4; at < node->length; at++)
        if (!of_a_name((unsigned char)node->text[at]) || strchr("*?!+/.<>=-", node->text[at])) return 0;
    return 1;
}

static int operation(const struct node *node) {
    if (node->kind != SYMBOL) return 0;
    for (const char *const *each = OPERATIONS; *each; each++)
        if (begins(node, *each)) return 1;
    return 0;
}

/* The name of a kernel routine: small letters, digits and underscores, with an underscore among them, which no operation's name has. */
static int routine(const struct node *node) {
    size_t at, joined = 0;
    if (node->kind != SYMBOL) return 0;
    for (at = 0; at < node->length; at++) {
        char c = node->text[at];
        if (c == '_') joined++;
        else if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'))) return 0;
    }
    return joined > 0;
}

/* A filter: a string, a regular expression, a word a filter takes or a call of a filter on filters. No operation's name is one, so no
 * defined list of names can stand for an operation. */
static void filter(const struct node *node) {
    if (node->kind == STRING || node->kind == REGEX) return;
    if (node->kind == SYMBOL) {
        if (!value(node)) refuse("the profile names a word no filter here takes");
        return;
    }
    const struct node *head = node->first;
    if (!among(head, FILTERS)) refuse("the profile calls something that is no filter");
    for (const struct node *each = head->next; each; each = each->next)
        if (is(head, "kernel-mig-routine") && routine(each))
            continue;
        else
            filter(each);
}

/* An argument of `allow` or `deny`: an operation, a filter or a modifier that changes what is reported and none that changes what is
 * allowed. */
static void argument(const struct node *node) {
    if (node->kind == SYMBOL && operation(node)) {
        if (names >= MOST_NAMED) refuse("the profile names too many operations");
        named[names++] = node;
        return;
    }
    if (node->kind == LIST && is(node->first, "with")) {
        const struct node *how = node->first->next;
        if (is(how, "message") && how->next && how->next->kind == STRING && !how->next->next) return;
        if ((is(how, "report") || is(how, "no-report") || is(how, "no-log")) && !how->next) return;
        refuse("the profile asks for a modifier that is not allowed");
    }
    filter(node);
}

/* `(allow process-exec (literal PATH) (with no-sandbox))`, exactly, PATH this program's: the only rule that has a program start with no
 * sandbox. This one applies the fence again, which is how a fenced run inside a fenced run still applies sandboxes. */
static int back_here(const struct node *form) {
    const struct node *head = form->first, *operation = head ? head->next : NULL, *where = operation ? operation->next : NULL;
    const struct node *how = where ? where->next : NULL;
    char quoted[PATH_MAX + 3];
    if (!is(head, "allow") || !is(operation, "process-exec") || !where || where->kind != LIST || !how || how->kind != LIST || how->next) return 0;
    if (!is(how->first, "with") || !is(how->first->next, "no-sandbox") || how->first->next->next) return 0;
    const struct node *call = where->first, *path = call ? call->next : NULL;
    if (!is(call, "literal") || !path || path->kind != STRING || path->next) return 0;
    snprintf(quoted, sizeof quoted, "\"%s\"", SELF);
    return strlen(quoted) == path->length && memcmp(quoted, path->text, path->length) == 0;
}

static void form_allowed(const struct node *form) {
    if (form->kind != LIST) refuse("the profile holds something outside a form");
    const struct node *head = form->first;
    if (is(head, "version")) {
        if (!is(head->next, "1") || head->next->next) refuse("only version 1 of the profile language is read");
    } else if (is(head, "define")) {
        const struct node *name = head->next;
        if (!name || !numbered(name, "names-") || !name->next || name->next->kind != LIST || name->next->next)
            refuse("only a list of names may be defined");
        filter(name->next);
    } else if (is(head, "allow") || is(head, "deny")) {
        if (back_here(form)) return;
        for (const struct node *each = head->next; each; each = each->next) argument(each);
    } else {
        refuse("the profile holds a form no profile here uses");
    }
}

/* Writing it out again. */

struct text {
    char *held;
    size_t length, room;
};

static void put(struct text *out, const char *bytes, size_t length) {
    if (out->length + length + 1 > out->room) {
        out->room = (out->length + length + 1) * 2;
        out->held = realloc(out->held, out->room);
        if (!out->held) fail("no memory for the profile");
    }
    memcpy(out->held + out->length, bytes, length);
    out->length += length;
    out->held[out->length] = '\0';
}

static void write_out(struct text *out, const struct node *node) {
    if (node->kind != LIST) {
        put(out, node->text, node->length);
        return;
    }
    put(out, "(", 1);
    for (const struct node *each = node->first; each; each = each->next) {
        write_out(out, each);
        if (each->next) put(out, " ", 1);
    }
    put(out, ")", 1);
}

static void deny(struct text *out, const char *operation, size_t length, const char *over) {
    put(out, "(deny ", 6);
    put(out, operation, length);
    put(out, " ", 1);
    put(out, over, strlen(over));
    put(out, ")\n", 2);
}

/* Refuse each file operation the profile named by that name too: reading what the fence refuses to read, writing where it refuses to write,
 * and both for any other, which only refuses more. Looking at a file (its metadata, whether it is there) is refused only where the fence
 * refuses that. */
static void again(struct text *out) {
    for (size_t at = 0; at < names; at++) {
        const struct node *each = named[at];
        if (!begins(each, "file") || is(each, "file*") || is(each, "file-ioctl") || is(each, "file-map-executable")) continue;
        if (is(each, "file-read-metadata") || is(each, "file-test-existence")) {
            deny(out, each->text, each->length, LOOKS);
        } else if (is(each, "file-read*")) {
            deny(out, "file-read-data", strlen("file-read-data"), READS);
            deny(out, "file-read-xattr", strlen("file-read-xattr"), READS);
            deny(out, "file-read-metadata", strlen("file-read-metadata"), LOOKS);
        } else {
            if (!begins(each, "file-write")) deny(out, each->text, each->length, READS);
            if (!begins(each, "file-read")) deny(out, each->text, each->length, WRITES);
        }
    }
}

static int names_a_unix_socket(const struct node *node) {
    for (; node; node = node->next)
        if (is(node, "unix-socket") || (node->kind == LIST && names_a_unix_socket(node->first))) return 1;
    return 0;
}

/* The fence's one rule on the network that only refuses what is beyond this machine ends every refusal of a port before it, whatever the
   profile asked (checked on 26.6): a refusal the profile names is written again after the fence, which only refuses more.
   A refusal of unix sockets, or of anything but the outbound connections that rule is on, is left where the profile wrote it: the fence's rule
   does not end it, and a profile that refuses a folder's sockets or every inbound connection and then allows one (a box's session bridge in the
   shared temporary folder; a port of its window handed to it) must keep the allowance it wrote after. */
static void remember_network_refusal(const struct node *form) {
    if (!is(form->first, "deny") || refusals >= MOST_NAMED || names_a_unix_socket(form->first)) return;
    for (const struct node *each = form->first->next; each; each = each->next)
        if (is(each, "network-outbound")) {
            refusing[refusals++] = form;
            return;
        }
}

static char *composed(const char *profile, size_t length) {
    const char *at = profile, *end = profile + length;
    struct text out = {0};
    int forms = 0;
    if (memchr(profile, '\0', length)) refuse("the profile holds a NUL");
    for (at = blank(at, end); at < end; at = blank(at, end)) {
        struct node *form = expression(&at, end, 0);
        form_allowed(form);
        remember_network_refusal(form);
        write_out(&out, form);
        put(&out, "\n", 1);
        forms++;
    }
    if (!forms) refuse("the profile is empty");
    put(&out, FENCE, strlen(FENCE));
    put(&out, "\n", 1);
    for (size_t at = 0; at < refusals; at++) {
        write_out(&out, refusing[at]);
        put(&out, "\n", 1);
    }
    again(&out);
    return out.held;
}

static int within(const char *path, const char *folder) {
    size_t length = strlen(folder);
    return strncmp(path, folder, length) == 0 && path[length] == '/';
}

/* A profile file is read only from inside ROOT or TEMP, whose contents the confined caller could pass as text anyway: this program reads outside
 * the sandbox, and must not be a way to read what the caller cannot. */
static char *read_profile(const char *name, size_t *length) {
    char real[PATH_MAX];
    struct stat info;
    if (!realpath(name, real) || (!within(real, ROOT) && !within(real, TEMP)))
        refuse("a profile file is read only from inside the run");
    int descriptor = open(real, O_RDONLY | O_NOFOLLOW_ANY | O_NONBLOCK);
    if (descriptor < 0) fail("the profile file cannot be read");
    if (fstat(descriptor, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size > MOST_PROFILE) refuse("that is no profile file");
    char *held = malloc((size_t)info.st_size + 1);
    if (!held) fail("no memory for the profile");
    ssize_t got = 0, more;
    while (got < info.st_size && (more = read(descriptor, held + got, (size_t)(info.st_size - got))) > 0) got += more;
    close(descriptor);
    held[got] = '\0';
    *length = (size_t)got;
    return held;
}

/* A profile too long for an argument is handed over as a pipe, which a process of this program's own, outside every sandbox, fills and closes.
   (A file with no name will not do: the system's sandbox-exec reads /dev/fd/N of one by its name and finds none.) */
static const char *unnamed(const char *text) {
    static char name[32];
    int ends[2];
    if (pipe(ends) != 0) fail("the profile cannot be handed over");
    pid_t feeder = fork();
    if (feeder < 0) fail("the profile cannot be handed over");
    if (feeder == 0) {
        close(ends[0]);
        size_t length = strlen(text), done = 0;
        while (done < length) {
            ssize_t more = write(ends[1], text + done, length - done);
            if (more <= 0) _exit(1);
            done += (size_t)more;
        }
        _exit(0);
    }
    close(ends[1]);
    snprintf(name, sizeof name, "/dev/fd/%d", ends[0]);
    return name;
}

static int traced(void) {
    struct kinfo_proc info;
    size_t size = sizeof info;
    int name[] = {CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()};
    memset(&info, 0, sizeof info);
    return sysctl(name, 4, &info, &size, NULL, 0) != 0 || (info.kp_proc.p_flag & P_TRACED) != 0;
}

int main(int argc, char **argv) {
    /* Whatever exception ports the caller left on this process are dropped before anything else. */
    task_set_exception_ports(mach_task_self(), EXC_MASK_ALL, MACH_PORT_NULL, EXCEPTION_DEFAULT, THREAD_STATE_NONE);
    thread_set_exception_ports(mach_thread_self(), EXC_MASK_ALL, MACH_PORT_NULL, EXCEPTION_DEFAULT, THREAD_STATE_NONE);
    if (traced()) refuse("a traced process is given nothing");
    if (argc == 2 && strcmp(argv[1], "--system-log") == 0) {
        char *log[] = {(char *)"/usr/bin/log", (char *)"stream", (char *)"--style", (char *)"ndjson", (char *)"--predicate",
                       (char *)PREDICATE, NULL};
        char *none[] = {NULL};
        execve(log[0], log, none);
        fail("log could not be started");
    }
    const char *text = NULL, *file = NULL;
    int at = 1;
    while (at < argc && argv[at][0] == '-') {
        if (strcmp(argv[at], "--") == 0) {
            at++;
            break;
        }
        if (strcmp(argv[at], "-p") == 0 && at + 1 < argc && !text && !file) {
            text = argv[at + 1];
        } else if (strcmp(argv[at], "-f") == 0 && at + 1 < argc && !text && !file) {
            file = argv[at + 1];
        } else {
            refuse("only -p PROFILE or -f FILE is taken, once");
        }
        at += 2;
    }
    if ((!text && !file) || at >= argc) refuse("usage: sandbox-exec (-p PROFILE | -f FILE) [--] COMMAND [WORD...]");
    size_t length = text ? strlen(text) : 0;
    if (file) text = read_profile(file, &length);
    if (length > MOST_PROFILE) refuse("the profile is too long");
    char *whole = composed(text, length);
    int words = argc - at;
    char **command = calloc((size_t)words + 5, sizeof *command);
    if (!command) fail("no memory for the command");
    int n = 0;
    command[n++] = (char *)APPLY;
    if (strlen(whole) <= MOST_ARGUMENT) {
        command[n++] = (char *)"-p";
        command[n++] = whole;
    } else {
        command[n++] = (char *)"-f";
        command[n++] = (char *)unnamed(whole);
    }
    command[n++] = (char *)"--";
    for (int each = at; each < argc; each++) command[n++] = argv[each];
    execv(APPLY, command);
    fail("sandbox-exec could not be started");
}
