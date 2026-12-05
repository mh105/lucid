#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>

typedef struct { const char *name; int wide; } VR;
static VR vrs[] = {
 {"AE",0},{"AS",0},{"AT",0},{"CS",0},{"DA",0},{"DS",0},
 {"DT",0},{"FD",0},{"FL",0},{"IS",0},{"LO",0},{"LT",0},
 {"OB",1},{"OD",1},{"OF",1},{"OL",1},{"OV",1},{"OW",1},
 {"PN",0},{"SH",0},{"SL",0},{"SQ",1},{"SS",0},{"ST",0},
 {"SV",1},{"TM",0},{"UC",1},{"UI",0},{"UL",0},{"UN",1},
 {"UR",1},{"US",0},{"UT",1},{"UV",1}
};
#define NVR (sizeof(vrs)/sizeof(vrs[0]))
typedef struct { PyObject *texts[NVR]; } ScanState;
static int vr_index(const unsigned char *p) {
    for (int i=0;i<(int)NVR;i++)
        if (p[0]==(unsigned char)vrs[i].name[0] && p[1]==(unsigned char)vrs[i].name[1]) return i;
    return -1;
}
static uint16_t u16(const unsigned char *p) { return p[0] | ((uint16_t)p[1]<<8); }
static uint32_t u32(const unsigned char *p) { return u16(p) | ((uint32_t)u16(p+2)<<16); }
static int charset_ok(const unsigned char *p, Py_ssize_t n) {
    while(n && (p[n-1]==' ' || p[n-1]==0)) n--;
    return n==0 || (n==8 && memcmp(p,"ISO_IR 6",8)==0)
           || (n==10 && (memcmp(p,"ISO_IR 100",10)==0 || memcmp(p,"ISO_IR 192",10)==0));
}
static PyObject *scan(PyObject *self, PyObject *args) {
    ScanState *state=PyModule_GetState(self);
    PyObject *data,*raw_cls,*tag_cls,*empty;
    Py_ssize_t begin,defer;
    if(!PyArg_ParseTuple(args,"OnnOOO",&data,&begin,&defer,&raw_cls,&tag_cls,&empty)) return NULL;
    if(!PyBytes_Check(data) || !PyList_Check(empty) || PyList_Size(empty)!=(Py_ssize_t)NVR) {
        PyErr_SetString(PyExc_TypeError,"bytes and per-VR empty values required"); return NULL;
    }
    Py_ssize_t size=PyBytes_Size(data),at=begin;
    const unsigned char *p=(const unsigned char*)PyBytes_AsString(data);
    if(begin<0 || begin>size) { PyErr_SetString(PyExc_ValueError,"invalid start"); return NULL; }
    /* Validate eligibility before allocating any raw elements. Every exceptional
       encoding/length/charset is left to the original reader for exact warnings. */
    Py_ssize_t elements=0;
    while(size-at>=8) {
        if ((elements++ & 4095)==0 && PyErr_CheckSignals()<0) return NULL;
        int i=vr_index(p+at+4); uint32_t tag=u32(p+at);
        /* u32 stores little-endian tag bytes; DICOM tag integer swaps its halves. */
        tag=(tag<<16)|(tag>>16);
        if(i<0 || (tag>>16)==0xfffe) Py_RETURN_NONE;
        Py_ssize_t start=at+(vrs[i].wide?12:8);
        if(start>size) Py_RETURN_NONE;
        uint32_t length=vrs[i].wide?u32(p+at+8):u16(p+at+6);
        if(length==UINT32_MAX || (uint64_t)length>(uint64_t)(size-start)) Py_RETURN_NONE;
        if(tag==0x00080005 && (strcmp(vrs[i].name,"CS") || !charset_ok(p+start,length))) Py_RETURN_NONE;
        at=start+length;
    }
    PyObject *result=PyDict_New(); if(!result) return NULL;
    at=begin;
    while(size-at>=8) {
        if ((elements++ & 1023)==0 && PyErr_CheckSignals()<0) goto error;
        int i=vr_index(p+at+4); uint32_t rawtag=u32(p+at),tag=(rawtag<<16)|(rawtag>>16);
        Py_ssize_t start=at+(vrs[i].wide?12:8);
        uint32_t length=vrs[i].wide?u32(p+at+8):u16(p+at+6);
        PyObject *number=PyLong_FromUnsignedLong(tag),*tag_obj=NULL,*len_obj=NULL,*offset=NULL,*value=NULL,*raw=NULL;
        if(!number) goto error;
        tag_obj=PyObject_CallFunctionObjArgs(tag_cls,number,NULL); Py_DECREF(number);
        if(!tag_obj) goto error;
        len_obj=PyLong_FromUnsignedLong(length); offset=PyLong_FromSsize_t(start);
        if(defer>=0 && (Py_ssize_t)length>defer && tag!=0x00080005) { value=Py_None;Py_INCREF(value); }
        else if(!length) { value=PyList_GetItem(empty,i);Py_XINCREF(value); }
        else value=PyBytes_FromStringAndSize((const char*)p+start,length);
        if(!len_obj || !offset || !value) {Py_XDECREF(tag_obj);Py_XDECREF(len_obj);Py_XDECREF(offset);Py_XDECREF(value);goto error;}
        raw=PyObject_CallFunctionObjArgs(raw_cls,tag_obj,state->texts[i],len_obj,value,offset,Py_False,Py_True,NULL);
        Py_DECREF(len_obj);Py_DECREF(offset);Py_DECREF(value);
        if(!raw) {Py_DECREF(tag_obj);goto error;}
        int failed=PyDict_SetItem(result,tag_obj,raw);Py_DECREF(tag_obj);Py_DECREF(raw);
        if(failed<0) goto error;
        at=start+length;
    }
    return result;
error:
    Py_DECREF(result);return NULL;
}
static PyMethodDef methods[]={{"scan",scan,METH_VARARGS,"Scan ordinary explicit-VR little-endian bytes; None requests pydicom."},{NULL,NULL,0,NULL}};
static void scan_free(void *module) {
    ScanState *state=PyModule_GetState((PyObject*)module);
    if(state) for(int i=0;i<(int)NVR;i++) Py_XDECREF(state->texts[i]);
}
static struct PyModuleDef module={PyModuleDef_HEAD_INIT,"_rawscan",NULL,sizeof(ScanState),methods,NULL,NULL,NULL,scan_free};
PyMODINIT_FUNC PyInit__rawscan(void) {
    PyObject *result=PyModule_Create(&module);
    if(!result) return NULL;
    ScanState *state=PyModule_GetState(result);
    for(int i=0;i<(int)NVR;i++) {
        state->texts[i]=PyUnicode_InternFromString(vrs[i].name);
        if(!state->texts[i]) { Py_DECREF(result);return NULL; }
    }
    return result;
}
