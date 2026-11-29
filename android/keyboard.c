#define _GNU_SOURCE
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/usb/functionfs.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define REPORT_SIZE 8
static const uint8_t report_descriptor[] = {
    0x05,0x01, 0x09,0x06, 0xa1,0x01, 0x05,0x07, 0x19,0xe0, 0x29,0xe7,
    0x15,0x00, 0x25,0x01, 0x75,0x01, 0x95,0x08, 0x81,0x02,
    0x95,0x01, 0x75,0x08, 0x81,0x01, 0x95,0x05, 0x75,0x01,
    0x05,0x08, 0x19,0x01, 0x29,0x05, 0x91,0x02, 0x95,0x01,
    0x75,0x03, 0x91,0x01, 0x95,0x06, 0x75,0x08, 0x15,0x00,
    0x25,0x65, 0x05,0x07, 0x19,0x00, 0x29,0x65, 0x81,0x00, 0xc0
};
#define LE32(n) (n), 0, 0, 0
#define HID_DESC 9, 0x21, 0x11, 0x01, 0, 1, 0x22, sizeof(report_descriptor), 0
#define SPEED_DESCRIPTORS(interval) \
    9, 4, 0, 0, 1, 3, 1, 1, 0, HID_DESC, 7, 5, 0x81, 3, REPORT_SIZE, 0, interval
static const uint8_t descriptors[] = {
    LE32(FUNCTIONFS_DESCRIPTORS_MAGIC_V2), LE32(70),
    LE32(FUNCTIONFS_HAS_FS_DESC | FUNCTIONFS_HAS_HS_DESC),
    LE32(3), LE32(3), SPEED_DESCRIPTORS(4), SPEED_DESCRIPTORS(6)
};
static const uint8_t strings[] = {
    LE32(FUNCTIONFS_STRINGS_MAGIC), LE32(16), LE32(0), LE32(0)
};
static const uint8_t hid_descriptor[] = {HID_DESC};
static int ep0, ep1;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int enabled;
static uint8_t current[REPORT_SIZE];
static uint8_t idle, protocol = 1, leds;

static void fatal(const char *what) {
    perror(what);
    exit(1);
}

static int send_report(const uint8_t *report) {
    if (write(ep1, report, REPORT_SIZE) != REPORT_SIZE) {
        perror("interrupt IN");
        return -1;
    }
    pthread_mutex_lock(&lock);
    memcpy(current, report, REPORT_SIZE);
    pthread_mutex_unlock(&lock);
    return 0;
}

/* STDIN carries complete 8-byte reports over one non-PTY ADB shell. */
static void *forward(void *unused) {
    (void)unused;
    uint8_t report[REPORT_SIZE];
    for (;;) {
        size_t count = fread(report, 1, sizeof(report), stdin);
        pthread_mutex_lock(&lock);
        int attached = enabled;
        pthread_mutex_unlock(&lock);
        if (count != sizeof(report)) {
            if (attached) {
                memset(report, 0, sizeof(report));
                send_report(report);
            }
            exit(count != 0 || ferror(stdin));
        }
        /* Never replay keys across a USB reconnect. */
        if (attached && send_report(report) < 0)
            exit(1);
    }
}

static void control(const struct usb_ctrlrequest *setup) {
    uint8_t type = setup->bRequestType;
    uint8_t request = setup->bRequest;
    unsigned value = le16toh(setup->wValue);
    size_t length = le16toh(setup->wLength);
    uint8_t report[REPORT_SIZE];
    const uint8_t *response = NULL;
    size_t size = 0;
    int result;

    fprintf(stderr, "SETUP %02x %02x %04x %zu\n", type, request, value, length);
    if (type == 0x81 && request == USB_REQ_GET_DESCRIPTOR) {
        if ((value >> 8) == 0x22) {
            response = report_descriptor;
            size = sizeof(report_descriptor);
        } else if ((value >> 8) == 0x21) {
            response = hid_descriptor;
            size = sizeof(hid_descriptor);
        }
    } else if (type == 0xa1) {
        switch (request) {
        case 1:
            if ((value >> 8) == 1) {
                pthread_mutex_lock(&lock);
                memcpy(report, current, sizeof(report));
                pthread_mutex_unlock(&lock);
                response = report;
                size = sizeof(report);
            } else if ((value >> 8) == 2) {
                response = &leds;
                size = 1;
            }
            break;
        case 2:
            response = &idle;
            size = 1;
            break;
        case 3:
            response = &protocol;
            size = 1;
            break;
        }
    } else if (type == 0x21) {
        if (request == 9 && (value >> 8) == 2 && length == 1) {
            result = read(ep0, &leds, 1);
            goto done;
        }
        if (length == 0 && (request == 10 || (request == 11 && value <= 1))) {
            if (request == 10)
                idle = value >> 8;
            else
                protocol = value;
            result = read(ep0, report, 0);
            goto done;
        }
    }
    if (response) {
        result = write(ep0, response, size < length ? size : length);
    } else if (type & USB_DIR_IN) {
        result = read(ep0, report, 0);
    } else {
        result = write(ep0, report, 0);
    }
done:
    if (result < 0 && errno != EL2HLT && errno != EIDRM)
        perror("control transfer");
}

int main(int argc, char **argv) {
    _Static_assert(sizeof(descriptors) == 70, "descriptor length");
    if (argc != 2)
        return 2;
    if (chdir(argv[1]))
        fatal("FunctionFS directory");
    ep0 = open("ep0", O_RDWR | O_CLOEXEC);
    if (ep0 < 0)
        fatal("open ep0");
    if (write(ep0, descriptors, sizeof(descriptors)) != sizeof(descriptors))
        fatal("register keyboard descriptors");
    if (write(ep0, strings, sizeof(strings)) != sizeof(strings))
        fatal("register keyboard strings");
    ep1 = open("ep1", O_WRONLY | O_CLOEXEC);
    if (ep1 < 0)
        fatal("open ep1");
    pthread_t sender;
    int result = pthread_create(&sender, NULL, forward, NULL);
    if (result) {
        errno = result;
        fatal("start report sender");
    }
    puts("READY");
    fflush(stdout);
    for (;;) {
        struct usb_functionfs_event event;
        if (read(ep0, &event, sizeof(event)) != sizeof(event))
            fatal("read FunctionFS event");
        fprintf(stderr, "FunctionFS event %u\n", event.type);
        switch (event.type) {
        case FUNCTIONFS_SETUP:
            control(&event.u.setup);
            break;
        case FUNCTIONFS_ENABLE:
        case FUNCTIONFS_DISABLE:
        case FUNCTIONFS_UNBIND:
            pthread_mutex_lock(&lock);
            enabled = event.type == FUNCTIONFS_ENABLE;
            if (!enabled)
                memset(current, 0, sizeof(current));
            pthread_mutex_unlock(&lock);
            if (enabled) {
                puts("CONFIGURED");
                fflush(stdout);
            }
            break;
        }
    }
}
