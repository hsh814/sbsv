#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include "sbsv_internal.h"

#include <string.h>

#define NATIVE_PARSER_CAPSULE "sbsv._native.Parser"

typedef struct {
    PyObject* schema_name;
    PyObject** field_names;
    size_t field_count;
} native_schema_cache;

typedef struct {
    sbsv_parser* parser;
    PyObject* custom_types;
    PyObject* row_type;
    native_schema_cache* schema_caches;
    size_t schema_cache_count;
} native_parser;

typedef struct {
    PyObject* converter;
    size_t length;
    char input[];
} native_custom_value;


static PyObject* NativeParseError = NULL;

static int unicode_as_c_string(
    PyObject* value,
    const char** output,
    Py_ssize_t* length,
    const char* context
) {
    const char* encoded;
    Py_ssize_t encoded_length;

    if (!PyUnicode_Check(value)) {
        PyErr_Format(PyExc_TypeError, "%s must be str", context);
        return 0;
    }
    encoded = PyUnicode_AsUTF8AndSize(value, &encoded_length);
    if (encoded == NULL) {
        return 0;
    }
    if (memchr(encoded, '\0', (size_t)encoded_length) != NULL) {
        PyErr_Format(PyExc_ValueError, "%s contains an embedded NUL character", context);
        return 0;
    }
    *output = encoded;
    *length = encoded_length;
    return 1;
}

static void set_status_error(sbsv_status status, const sbsv_parser* parser, PyObject* exception) {
    const char* detail;
    if (status == SBSV_ERR_ALLOC) {
        PyErr_NoMemory();
        return;
    }
    detail = sbsv_parser_last_error(parser);
    PyErr_SetString(exception, detail == NULL ? sbsv_status_str(status) : detail);
}

static PyObject* value_to_python(const sbsv_value* value) {
    PyObject* result;
    size_t i;

    switch (value->type) {
        case SBSV_VALUE_NULL:
            Py_RETURN_NONE;
        case SBSV_VALUE_INT:
            return PyLong_FromLongLong(value->data.int_value);
        case SBSV_VALUE_UINT:
            return PyLong_FromUnsignedLongLong(value->data.uint_value);
        case SBSV_VALUE_BIG_INT:
            return PyLong_FromString(value->data.string_value, NULL, 10);
        case SBSV_VALUE_BIG_HEX:
            return PyLong_FromString(value->data.string_value, NULL, 16);
        case SBSV_VALUE_FLOAT:
            return PyFloat_FromDouble(value->data.float_value);
        case SBSV_VALUE_BOOL:
            return PyBool_FromLong(value->data.bool_value);
        case SBSV_VALUE_STRING:
            return PyUnicode_DecodeUTF8(
                value->data.string_value,
                (Py_ssize_t)strlen(value->data.string_value),
                "strict"
            );
        case SBSV_VALUE_LIST:
            result = PyList_New((Py_ssize_t)value->data.list.count);
            if (result == NULL) {
                return NULL;
            }
            for (i = 0; i < value->data.list.count; ++i) {
                PyObject* item = value_to_python(&value->data.list.items[i]);
                if (item == NULL) {
                    Py_DECREF(result);
                    return NULL;
                }
                PyList_SET_ITEM(result, (Py_ssize_t)i, item);
            }
            return result;
        case SBSV_VALUE_CUSTOM: {
            native_custom_value* custom = (native_custom_value*)value->data.custom_ptr;
            PyObject* input_object;
            if (custom == NULL) {
                Py_RETURN_NONE;
            }
            input_object = PyUnicode_DecodeUTF8(
                custom->input,
                (Py_ssize_t)custom->length,
                "strict"
            );
            if (input_object == NULL) {
                return NULL;
            }
            result = PyObject_CallFunctionObjArgs(
                custom->converter,
                input_object,
                NULL
            );
            Py_DECREF(input_object);
            return result;
        }
    }

    PyErr_SetString(PyExc_RuntimeError, "native parser returned an unknown value type");
    return NULL;
}

static void native_parser_clear_schema_caches(native_parser* state) {
    size_t i;
    if (state == NULL) {
        return;
    }
    for (i = 0; i < state->schema_cache_count; ++i) {
        native_schema_cache* cache = &state->schema_caches[i];
        size_t field_index;
        Py_XDECREF(cache->schema_name);
        for (field_index = 0; field_index < cache->field_count; ++field_index) {
            Py_XDECREF(cache->field_names[field_index]);
        }
        PyMem_Free(cache->field_names);
    }
    PyMem_Free(state->schema_caches);
}

static native_schema_cache* native_parser_get_schema_cache(
    native_parser* state,
    const sbsv_row* row
) {
    native_schema_cache* cache = &state->schema_caches[sbsv_row_schema_index(row)];
    size_t i;

    if (cache->schema_name != NULL) {
        return cache;
    }
    cache->schema_name = PyUnicode_InternFromString(row->schema_name);
    if (cache->schema_name == NULL) {
        return NULL;
    }
    if (row->field_count != 0) {
        cache->field_names = (PyObject**)PyMem_Calloc(row->field_count, sizeof(PyObject*));
        if (cache->field_names == NULL) {
            Py_CLEAR(cache->schema_name);
            PyErr_NoMemory();
            return NULL;
        }
    }
    for (i = 0; i < row->field_count; ++i) {
        cache->field_names[i] = PyUnicode_InternFromString(row->fields[i].name_with_tag);
        if (cache->field_names[i] == NULL) {
            while (i > 0) {
                --i;
                Py_DECREF(cache->field_names[i]);
            }
            PyMem_Free(cache->field_names);
            cache->field_names = NULL;
            Py_CLEAR(cache->schema_name);
            return NULL;
        }
    }
    cache->field_count = row->field_count;
    return cache;
}

static PyObject* row_to_python(native_parser* state, const sbsv_row* row) {
    native_schema_cache* cache;
    PyObject* result;
    size_t i;

    cache = native_parser_get_schema_cache(state, row);
    if (cache == NULL) {
        return NULL;
    }
    PyObject* id = PyLong_FromSsize_t(row->id == (size_t)-1 ? -1 : (Py_ssize_t)row->id);
    if (id == NULL) {
        return NULL;
    }
    result = PyObject_CallFunctionObjArgs(state->row_type, cache->schema_name, Py_None, id, NULL);
    Py_DECREF(id);
    if (result == NULL) {
        return NULL;
    }
    if (!PyDict_Check(result)) {
        Py_DECREF(result);
        PyErr_SetString(PyExc_TypeError, "row_type must construct a dict subtype");
        return NULL;
    }
    for (i = 0; i < row->field_count; ++i) {
        PyObject* field_value = value_to_python(&row->fields[i].value);
        int status;

        if (field_value == NULL) {
            Py_DECREF(result);
            return NULL;
        }
        status = PyDict_SetItem(result, cache->field_names[i], field_value);
        Py_DECREF(field_value);
        if (status < 0) {
            Py_DECREF(result);
            return NULL;
        }
    }
    return result;
}

static void native_custom_value_free(void* ptr) {
    PyMem_RawFree(ptr);
}

static sbsv_status python_custom_type(
    const char* input,
    sbsv_value* out_value,
    void* user_data
) {
    native_custom_value* custom;
    size_t input_length = strlen(input);

    custom = (native_custom_value*)PyMem_RawMalloc(sizeof(*custom) + input_length + 1);
    if (custom == NULL) {
        return SBSV_ERR_ALLOC;
    }
    custom->length = input_length;
    memcpy(custom->input, input, input_length + 1);
    custom->converter = (PyObject*)user_data;
    return sbsv_value_set_custom_ptr(
        out_value,
        custom,
        native_custom_value_free
    );
}

static native_parser* native_parser_from_capsule(PyObject* capsule) {
    return (native_parser*)PyCapsule_GetPointer(capsule, NATIVE_PARSER_CAPSULE);
}

static void native_parser_capsule_free(PyObject* capsule) {
    native_parser* state = native_parser_from_capsule(capsule);
    if (state == NULL) {
        PyErr_Clear();
        return;
    }
    native_parser_clear_schema_caches(state);
    sbsv_parser_free(state->parser);
    Py_XDECREF(state->custom_types);
    Py_XDECREF(state->row_type);
    PyMem_Free(state);
}

static PyObject* native_compile_parser(PyObject* self, PyObject* args, PyObject* kwargs) {
    static char* keywords[] = {
        "schemas",
        "custom_types",
        "row_type",
        "ignore_unknown",
        "ignored_prefix",
        "save_ignored",
        NULL
    };
    PyObject* schemas_object;
    PyObject* custom_types_object;
    PyObject* row_type;
    PyObject* ignored_prefix_object = Py_None;
    PyObject* schemas = NULL;
    native_parser* state = NULL;
    int ignore_unknown = 1;
    int save_ignored = 0;
    Py_ssize_t i;
    sbsv_status status;

    (void)self;
    if (!PyArg_ParseTupleAndKeywords(
            args,
            kwargs,
            "OOO|pOp:compile_parser",
            keywords,
            &schemas_object,
            &custom_types_object,
            &row_type,
            &ignore_unknown,
            &ignored_prefix_object,
            &save_ignored)) {
        return NULL;
    }
    if (!PyDict_Check(custom_types_object)) {
        PyErr_SetString(PyExc_TypeError, "custom_types must be a dict");
        return NULL;
    }
    if (
        !PyType_Check(row_type)
        || !PyType_IsSubtype((PyTypeObject*)row_type, &PyDict_Type)
    ) {
        PyErr_SetString(PyExc_TypeError, "row_type must be a dict subtype");
        return NULL;
    }

    schemas = PySequence_Fast(schemas_object, "schemas must be a sequence of str");
    if (schemas == NULL) {
        return NULL;
    }
    state = (native_parser*)PyMem_Calloc(1, sizeof(native_parser));
    if (state == NULL) {
        Py_DECREF(schemas);
        return PyErr_NoMemory();
    }
    state->custom_types = PyDict_Copy(custom_types_object);
    if (state->custom_types == NULL) {
        Py_DECREF(schemas);
        PyMem_Free(state);
        return NULL;
    }
    Py_INCREF(row_type);
    state->row_type = row_type;
    state->parser = sbsv_parser_new(
        ignore_unknown ? SBSV_PARSER_DEFAULT : SBSV_PARSER_NO_IGNORE_UNKNOWN
    );
    if (state->parser == NULL) {
        Py_DECREF(schemas);
        Py_DECREF(state->custom_types);
        Py_DECREF(state->row_type);
        PyMem_Free(state);
        return PyErr_NoMemory();
    }

    {
        PyObject* key;
        PyObject* converter;
        Py_ssize_t position = 0;
        while (PyDict_Next(state->custom_types, &position, &key, &converter)) {
            const char* type_name;
            Py_ssize_t type_name_length;
            if (!PyCallable_Check(converter)) {
                PyErr_SetString(PyExc_TypeError, "custom type converter must be callable");
                goto fail;
            }
            if (!unicode_as_c_string(key, &type_name, &type_name_length, "custom type name")) {
                goto fail;
            }
            (void)type_name_length;
            status = sbsv_parser_add_custom_type(
                state->parser,
                type_name,
                python_custom_type,
                converter
            );
            if (status != SBSV_OK) {
                set_status_error(status, state->parser, PyExc_ValueError);
                goto fail;
            }
        }
    }

    if (ignored_prefix_object != Py_None) {
        const char* prefix;
        Py_ssize_t prefix_length;
        if (!unicode_as_c_string(
                ignored_prefix_object,
                &prefix,
                &prefix_length,
                "ignored_prefix")) {
            goto fail;
        }
        (void)prefix_length;
        status = sbsv_parser_ignore_prefix(state->parser, prefix, save_ignored);
        if (status != SBSV_OK) {
            set_status_error(status, state->parser, PyExc_ValueError);
            goto fail;
        }
    }

    for (i = 0; i < PySequence_Fast_GET_SIZE(schemas); ++i) {
        PyObject* schema_object = PySequence_Fast_GET_ITEM(schemas, i);
        const char* schema;
        Py_ssize_t schema_length;
        if (!unicode_as_c_string(schema_object, &schema, &schema_length, "schema")) {
            goto fail;
        }
        (void)schema_length;
        status = sbsv_parser_add_schema(state->parser, schema);
        if (status != SBSV_OK) {
            set_status_error(status, state->parser, PyExc_ValueError);
            goto fail;
        }
    }
    state->schema_cache_count = (size_t)PySequence_Fast_GET_SIZE(schemas);
    if (state->schema_cache_count != 0) {
        state->schema_caches = (native_schema_cache*)PyMem_Calloc(
            state->schema_cache_count, sizeof(native_schema_cache)
        );
        if (state->schema_caches == NULL) {
            PyErr_NoMemory();
            goto fail;
        }
    }
    Py_DECREF(schemas);

    {
        PyObject* capsule = PyCapsule_New(
            state,
            NATIVE_PARSER_CAPSULE,
            native_parser_capsule_free
        );
        if (capsule == NULL) {
            PyMem_Free(state->schema_caches);
            sbsv_parser_free(state->parser);
            Py_DECREF(state->custom_types);
            Py_DECREF(state->row_type);
            PyMem_Free(state);
        }
        return capsule;
    }

fail:
    Py_DECREF(schemas);
    sbsv_parser_free(state->parser);
    Py_DECREF(state->custom_types);
    Py_DECREF(state->row_type);
    PyMem_Free(state);
    return NULL;
}

static PyObject* native_parse_rows(PyObject* self, PyObject* args) {
    PyObject* capsule;
    PyObject* content_object;
    native_parser* state;
    const char* content;
    Py_ssize_t content_length;
    sbsv_status status;
    PyObject* rows;
    Py_ssize_t i;

    (void)self;
    if (!PyArg_ParseTuple(args, "OU:parse_rows", &capsule, &content_object)) {
        return NULL;
    }
    state = native_parser_from_capsule(capsule);
    if (state == NULL) {
        return NULL;
    }
    if (!unicode_as_c_string(content_object, &content, &content_length, "content")) {
        return NULL;
    }
    (void)content_length;

    Py_BEGIN_ALLOW_THREADS
    status = sbsv_parser_loads(state->parser, content);
    Py_END_ALLOW_THREADS
    if (status != SBSV_OK) {
        if (!PyErr_Occurred()) {
            set_status_error(status, state->parser, NativeParseError);
        }
        sbsv_parser_clear_rows(state->parser);
        return NULL;
    }

    Py_ssize_t count = (Py_ssize_t)sbsv_parser_row_count(state->parser);
    rows = PyList_New(count);
    if (rows == NULL) {
        sbsv_parser_clear_rows(state->parser);
        return NULL;
    }
    for (i = 0; i < count; ++i) {
        PyObject* row = row_to_python(state, sbsv_parser_row_at(state->parser, (size_t)i));
        if (row == NULL) {
            Py_DECREF(rows);
            sbsv_parser_clear_rows(state->parser);
            return NULL;
        }
        PyList_SET_ITEM(rows, i, row);
    }
    sbsv_parser_clear_rows(state->parser);
    return rows;
}

static PyObject* native_parse_line(PyObject* self, PyObject* args) {
    PyObject* capsule;
    PyObject* line_object;
    native_parser* state;
    const char* line;
    Py_ssize_t line_length;
    Py_ssize_t line_number = 0;
    sbsv_row* row = NULL;
    sbsv_status status;
    PyObject* result;

    (void)self;
    if (!PyArg_ParseTuple(args, "OU|n:parse_line", &capsule, &line_object, &line_number)) {
        return NULL;
    }
    state = native_parser_from_capsule(capsule);
    if (state == NULL) {
        return NULL;
    }
    if (!unicode_as_c_string(line_object, &line, &line_length, "line")) {
        return NULL;
    }
    (void)line_length;

    Py_BEGIN_ALLOW_THREADS
    status = sbsv_parser_parse_line_detached(
        state->parser,
        line,
        (size_t)line_number,
        &row
    );
    Py_END_ALLOW_THREADS
    if (status != SBSV_OK) {
        if (!PyErr_Occurred()) {
            set_status_error(status, state->parser, NativeParseError);
        }
        return NULL;
    }
    if (row == NULL) {
        Py_RETURN_NONE;
    }
    result = row_to_python(state, row);
    sbsv_row_free(row);
    return result;
}

static PyObject* native_version(PyObject* self, PyObject* ignored) {
    (void)self;
    (void)ignored;
    return Py_BuildValue(
        "(iii)",
        SBSV_VERSION_MAJOR,
        SBSV_VERSION_MINOR,
        SBSV_VERSION_PATCH
    );
}

static PyMethodDef native_methods[] = {
    {
        "compile_parser",
        (PyCFunction)(void (*)(void))native_compile_parser,
        METH_VARARGS | METH_KEYWORDS,
        PyDoc_STR("Compile schemas and custom converters into a reusable parser.")
    },
    {
        "parse_rows",
        native_parse_rows,
        METH_VARARGS,
        PyDoc_STR("Parse SBSV content with a compiled parser.")
    },
    {
        "parse_line",
        native_parse_line,
        METH_VARARGS,
        PyDoc_STR("Parse one SBSV line with a compiled parser.")
    },
    {
        "version",
        native_version,
        METH_NOARGS,
        PyDoc_STR("Return the linked libsbsv version.")
    },
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef native_module = {
    PyModuleDef_HEAD_INIT,
    "_native",
    "Native libsbsv bridge.",
    -1,
    native_methods,
    NULL,
    NULL,
    NULL,
    NULL
};

PyMODINIT_FUNC PyInit__native(void) {
    PyObject* module = PyModule_Create(&native_module);
    if (module == NULL) {
        return NULL;
    }
    NativeParseError = PyErr_NewException(
        "sbsv._native.NativeParseError",
        PyExc_ValueError,
        NULL
    );
    if (NativeParseError == NULL) {
        Py_DECREF(module);
        return NULL;
    }
    if (PyModule_AddObject(module, "NativeParseError", NativeParseError) < 0) {
        Py_DECREF(NativeParseError);
        NativeParseError = NULL;
        Py_DECREF(module);
        return NULL;
    }
    return module;
}
