/* The phone's Python: CPython's own command line. Android runs a program only from the package's library folder, so the
   interpreter is built there as `libpoolhouse_python.so` (app/android/python_bundle.py). */
#include <Python.h>

int main(int argc, char **argv)
{
    return Py_BytesMain(argc, argv);
}
