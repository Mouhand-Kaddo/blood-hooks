#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>

enum { MAX_PROGRAMS = 8, WARMUP_ROUNDS = 50 };

extern char **environ;

struct program {
    const char *label;
    char **argv;
    double *samples;
};

static void fail(const char *what, int error) {
    fprintf(stderr, "lat: %s: %s\n", what, strerror(error));
    exit(1);
}

static int ascending(const void *left, const void *right) {
    double a = *(const double *)left;
    double b = *(const double *)right;
    return (a > b) - (a < b);
}

static double run_once_ms(const struct program *program, const char *input) {
    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_addopen(&actions, 0, input, O_RDONLY, 0);
    posix_spawn_file_actions_addopen(&actions, 1, "/dev/null", O_WRONLY, 0);

    struct timespec start, end;
    pid_t child;
    int status;
    clock_gettime(CLOCK_MONOTONIC, &start);
    int error = posix_spawn(&child, program->argv[0], &actions, NULL, program->argv, environ);
    if (error) fail(program->argv[0], error);
    if (waitpid(child, &status, 0) < 0) fail("waitpid", errno);
    clock_gettime(CLOCK_MONOTONIC, &end);
    posix_spawn_file_actions_destroy(&actions);

    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        fprintf(stderr, "lat: %s failed with wait status %d\n", program->label, status);
        exit(1);
    }
    return (end.tv_sec - start.tv_sec) * 1e3 + (end.tv_nsec - start.tv_nsec) / 1e6;
}

int main(int argc, char **argv) {
    struct program programs[MAX_PROGRAMS];
    int count = 0;
    int rounds = argc > 1 ? atoi(argv[1]) : 0;

    for (int i = 3; i < argc; i++) {
        if (strcmp(argv[i], "--") != 0) continue;
        argv[i] = NULL;
        if (count == MAX_PROGRAMS || i + 2 >= argc) {
            rounds = 0;
            break;
        }
        programs[count].label = argv[i + 1];
        programs[count].argv = &argv[i + 2];
        count++;
    }
    if (rounds < 1 || count == 0) {
        fprintf(stderr, "usage: lat ROUNDS INPUT -- LABEL PROGRAM [ARG...] [-- LABEL PROGRAM [ARG...]]...\n");
        return 2;
    }

    for (int p = 0; p < count; p++) {
        programs[p].samples = malloc((size_t)rounds * sizeof(double));
        if (!programs[p].samples) fail("malloc", errno);
    }
    for (int round = -WARMUP_ROUNDS; round < rounds; round++) {
        for (int p = 0; p < count; p++) {
            double elapsed = run_once_ms(&programs[p], argv[2]);
            if (round >= 0) programs[p].samples[round] = elapsed;
        }
    }
    printf("%-16s %9s %9s %9s\n", "ms per launch", "min", "p25", "median");
    for (int p = 0; p < count; p++) {
        double *samples = programs[p].samples;
        qsort(samples, (size_t)rounds, sizeof(double), ascending);
        printf("%-16s %9.3f %9.3f %9.3f\n", programs[p].label, samples[0], samples[rounds / 4], samples[rounds / 2]);
    }
    return 0;
}
