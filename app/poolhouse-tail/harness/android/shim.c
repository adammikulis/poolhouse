// The harness's JNI shim: the same C functions the pool node calls, reached from Java.
#include <jni.h>
#include <stdint.h>

#include "libpoolhousetail.h"

static void thrown(JNIEnv *env, char *failure) {
    (*env)->ThrowNew(env, (*env)->FindClass(env, "java/lang/RuntimeException"), failure ? failure : "failed");
    if (failure) ph_tail_free(failure);
}

static jstring handed(JNIEnv *env, char *said, char *failure) {
    if (!said) {
        thrown(env, failure);
        return NULL;
    }
    jstring out = (*env)->NewStringUTF(env, said);
    ph_tail_free(said);
    return out;
}

JNIEXPORT void JNICALL Java_app_poolhouse_tailspike_Spike_setInterfaces(JNIEnv *env, jclass type, jstring json) {
    const char *text = (*env)->GetStringUTFChars(env, json, NULL);
    char *failure = NULL;
    if (ph_tail_set_interfaces((char *)text, &failure)) thrown(env, failure);
    (*env)->ReleaseStringUTFChars(env, json, text);
}

JNIEXPORT jstring JNICALL Java_app_poolhouse_tailspike_Spike_interfaces(JNIEnv *env, jclass type) {
    char *failure = NULL;
    char *said = ph_tail_interfaces(&failure);
    return handed(env, said, failure);
}

JNIEXPORT jlong JNICALL Java_app_poolhouse_tailspike_Spike_start(JNIEnv *env, jclass type, jstring dir, jstring device) {
    const char *folder = (*env)->GetStringUTFChars(env, dir, NULL);
    const char *name = (*env)->GetStringUTFChars(env, device, NULL);
    char *failure = NULL;
    long long node = ph_tail_start((char *)folder, (char *)name, (char *)"", (char *)"", &failure);
    (*env)->ReleaseStringUTFChars(env, dir, folder);
    (*env)->ReleaseStringUTFChars(env, device, name);
    if (node < 0) thrown(env, failure);
    return node;
}

JNIEXPORT jstring JNICALL Java_app_poolhouse_tailspike_Spike_signIn(JNIEnv *env, jclass type, jlong node, jint milliseconds) {
    char *failure = NULL;
    char *said = ph_tail_sign_in(node, milliseconds, &failure);
    return handed(env, said, failure);
}

JNIEXPORT void JNICALL Java_app_poolhouse_tailspike_Spike_close(JNIEnv *env, jclass type, jlong node) {
    char *failure = NULL;
    if (ph_tail_close(node, &failure)) thrown(env, failure);
}
