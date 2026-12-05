package com.photopipeline.relay;

import android.hardware.usb.UsbConfiguration;
import android.hardware.usb.UsbConstants;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbDeviceConnection;
import android.hardware.usb.UsbEndpoint;
import android.hardware.usb.UsbInterface;
import android.hardware.usb.UsbManager;

import java.io.Closeable;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

public class CanonPtp implements Closeable {
    public static final int CANON_VENDOR = 0x04A9;

    private static final int OP_GET_DEVICE_INFO = 0x1001;
    private static final int OP_OPEN_SESSION = 0x1002;
    private static final int OP_CLOSE_SESSION = 0x1003;
    private static final int OP_GET_STORAGE_IDS = 0x1004;
    private static final int OP_GET_OBJECT_HANDLES = 0x1007;
    private static final int OP_GET_OBJECT_INFO = 0x1008;
    private static final int OP_GET_OBJECT = 0x1009;

    private static final int RC_OK = 0x2001;
    private static final int RC_GENERAL_ERROR = 0x2002;
    private static final int RC_SESSION_NOT_OPEN = 0x2003;
    private static final int RC_INVALID_TRANSACTION_ID = 0x2004;
    private static final int RC_OPERATION_NOT_SUPPORTED = 0x2005;
    private static final int RC_INCOMPLETE_TRANSFER = 0x2007;
    private static final int RC_INVALID_STORAGE_ID = 0x2008;
    private static final int RC_INVALID_OBJECT = 0x2009;
    private static final int RC_ACCESS_DENIED = 0x200F;
    private static final int RC_DEVICE_BUSY = 0x2019;
    private static final int RC_SESSION_ALREADY_OPEN = 0x201E;

    private static final int ALL_STORAGE = 0xFFFFFFFF;
    // PTP GetObjectHandles: ObjectHandle 0xFFFFFFFF = every object in the storage,
    // 0x00000000 = root only. Canon has historically answered either, so enumerate both.
    private static final int ALL_OBJECTS = 0xFFFFFFFF;
    private static final int ROOT_OBJECTS = 0x00000000;
    private static final int FORMAT_ASSOCIATION = 0x3001;

    private static final int MAX_OBJECT = 200 * 1024 * 1024;
    private static final int USB_CHUNK = 16 * 1024;
    private static final int IO_BUFFER = 64 * 1024;
    private static final int USB_MAX_PACKET = 512;
    private static final int WRITE_TIMEOUT_MS = 4000;
    private static final int READ_TIMEOUT_MS = 12000;
    private static final int WRITE_RETRIES = 2;
    private static final int READ_RETRIES = 2;

    private UsbDeviceConnection connection;
    private UsbInterface usbInterface;
    private UsbEndpoint in;
    private UsbEndpoint out;
    private UsbEndpoint eventIn;
    private int interfaceId;
    private int transaction = 1;
    private boolean session;
    private String model = "Canon";
    private UsbConfiguration usbConfig;
    private final byte[] ioBuffer = new byte[IO_BUFFER];
    private int ioPos;
    private int ioLen;

    public String model() {
        return model;
    }

    public boolean isOpen() {
        return connection != null;
    }

    public boolean open(UsbManager manager, UsbDevice device) {
        PtpLog.d("open: device=" + (device == null ? "null" : ("vid=0x"
                + Integer.toHexString(device.getVendorId()) + " pid=0x"
                + Integer.toHexString(device.getProductId()) + " ifaces="
                + device.getInterfaceCount())));
        if (device == null || device.getVendorId() != CANON_VENDOR) {
            PtpLog.w("open: not a Canon device, abort");
            return false;
        }
        UsbDeviceConnection candidate = manager.openDevice(device);
        PtpLog.d("open: openDevice -> " + (candidate == null ? "null (DENIED/NO PERMISSION)" : "ok"));
        if (candidate == null) return false;
        UsbInterface chosen = null;
        UsbEndpoint chosenIn = null;
        UsbEndpoint chosenOut = null;
        UsbEndpoint chosenEvent = null;
        for (int index = 0; index < device.getInterfaceCount(); index++) {
            UsbInterface intf = device.getInterface(index);
            UsbEndpoint bulkIn = null;
            UsbEndpoint bulkOut = null;
            UsbEndpoint intrIn = null;
            for (int e = 0; e < intf.getEndpointCount(); e++) {
                UsbEndpoint endpoint = intf.getEndpoint(e);
                if (endpoint.getType() == UsbConstants.USB_ENDPOINT_XFER_BULK) {
                    if (endpoint.getDirection() == UsbConstants.USB_DIR_IN) {
                        if (bulkIn == null) bulkIn = endpoint;
                    } else {
                        if (bulkOut == null) bulkOut = endpoint;
                    }
                } else if (endpoint.getType() == UsbConstants.USB_ENDPOINT_XFER_INT
                        && endpoint.getDirection() == UsbConstants.USB_DIR_IN) {
                    intrIn = endpoint;
                }
            }
            boolean ptp = intf.getInterfaceClass() == UsbConstants.USB_CLASS_STILL_IMAGE
                    && intf.getInterfaceSubclass() == 1
                    && intf.getInterfaceProtocol() == 1;
            PtpLog.d("open: iface[" + index + "] id=" + intf.getId()
                    + " class=0x" + Integer.toHexString(intf.getInterfaceClass())
                    + " sub=0x" + Integer.toHexString(intf.getInterfaceSubclass())
                    + " proto=0x" + Integer.toHexString(intf.getInterfaceProtocol())
                    + " ptp=" + ptp + " bulkIn=" + ep(bulkIn) + " bulkOut=" + ep(bulkOut)
                    + " intrIn=" + ep(intrIn));
            if (bulkIn == null || bulkOut == null) {
                PtpLog.w("open: iface[" + index + "] missing bulk endpoint, skip");
                continue;
            }
            if (ptp) {
                chosen = intf;
                chosenIn = bulkIn;
                chosenOut = bulkOut;
                chosenEvent = intrIn;
                PtpLog.d("open: iface[" + index + "] is the PTP interface");
                break;
            }
            if (chosen == null) {
                chosen = intf;
                chosenIn = bulkIn;
                chosenOut = bulkOut;
                chosenEvent = intrIn;
            }
        }
        if (chosen == null) {
            PtpLog.e("open: no usable interface with bulk in+out", null);
            candidate.close();
            return false;
        }
        boolean claimed = candidate.claimInterface(chosen, true);
        PtpLog.d("open: claimInterface(force=true) iface id=" + chosen.getId() + " -> " + claimed);
        if (!claimed) {
            candidate.close();
            return false;
        }
        connection = candidate;
        usbInterface = chosen;
        in = chosenIn;
        out = chosenOut;
        eventIn = chosenEvent;
        interfaceId = chosen.getId();
        transaction = 1;
        session = false;
        ioReset();
        try {
            if (device.getConfigurationCount() > 0) {
                usbConfig = device.getConfiguration(0);
                PtpLog.d("open: config id=" + usbConfig.getId());
            }
        } catch (Throwable error) {
            PtpLog.e("open: could not read configuration", error);
        }
        PtpLog.d("open: ready in=" + ep(in) + " out=" + ep(out) + " event=" + ep(eventIn));
        return true;
    }

    /**
     * Opens a PTP session the way libgphoto2 does for Canon bodies:
     * OpenSession must use TransactionID 0 (not 1), and Canon occasionally
     * returns a USB I/O error on the first attempt which is cleared with a
     * class-specific device-reset request (0x66) before retrying.
     */
    public void openSession() throws IOException {
        PtpLog.d("openSession: begin");
        int stale = drainStale();
        drainEvents();
        if (stale > 0) {
            // Leftover bytes mean a previous process abandoned a transaction mid-flight.
            // A Canon keeps the command pending and NAKs every new OUT write until the
            // pipe is reset at the USB level; draining alone is not enough.
            PtpLog.w("openSession: " + stale + " stale bytes from an abandoned transaction, resetting USB");
            recoverPipe("stale bytes on open");
        }
        int sessionId = 1;
        int lastCode = -1;
        IOException lastIo = null;
        for (int attempt = 1; attempt <= 4; attempt++) {
            if (attempt > 1) {
                PtpLog.w("openSession: retry attempt " + attempt + ", full reset first");
                recoverPipe("OpenSession retry " + attempt);
                sleepQuiet(200L * (attempt - 1));
            }
            try {
                int code = executeAt(OP_OPEN_SESSION, 0, sessionId);
                PtpLog.d("openSession: attempt " + attempt + " sessionId=" + sessionId
                        + " -> " + describe(code));
                if (code == RC_OK || code == RC_SESSION_ALREADY_OPEN) {
                    session = true;
                    transaction = 1;
                    drainEvents();
                    try {
                        long started = System.currentTimeMillis();
                        byte[] info = dataIn(OP_GET_DEVICE_INFO);
                        model = parseModel(info);
                        PtpLog.d("openSession: GetDeviceInfo bytes=" + (info == null ? -1 : info.length)
                                + " ms=" + (System.currentTimeMillis() - started)
                                + " model=" + model + " head=" + hex(info, 64));
                    } catch (IOException infoError) {
                        PtpLog.e("openSession: GetDeviceInfo failed (pipe may be desynced), resyncing", infoError);
                        recoverPipe("GetDeviceInfo failed");
                    }
                    PtpLog.d("openSession: OPEN sessionId=" + sessionId + " model=" + model);
                    return;
                }
                lastCode = code;
                if (code == RC_INVALID_TRANSACTION_ID) {
                    PtpLog.w("openSession: InvalidTransactionID, bumping sessionId to " + (sessionId + 1));
                    sessionId++;
                    continue;
                }
                if (code == RC_DEVICE_BUSY || code == RC_GENERAL_ERROR
                        || code == RC_INCOMPLETE_TRANSFER || code == RC_OPERATION_NOT_SUPPORTED) {
                    PtpLog.w("openSession: retryable code " + describe(code) + ", backoff");
                    sleepQuiet(200L * attempt);
                    continue;
                }
                throw new IOException("OpenSession failed: " + describe(code));
            } catch (IOException error) {
                PtpLog.e("openSession: attempt " + attempt + " IO error", error);
                lastIo = error;
                if (attempt < 4) {
                    recoverPipe("OpenSession IO error attempt " + attempt);
                }
            }
        }
        if (lastCode != -1) throw new IOException("OpenSession failed: " + describe(lastCode));
        if (lastIo != null) throw lastIo;
        throw new IOException("OpenSession failed");
    }

    /**
     * Sends the PTP DeviceReset class request and clears both bulk halts.
     * This is what makes a stalled Canon bulk pipe recoverable without a replug.
     */
    public void deviceReset() {
        if (connection == null) return;
        try {
            int rc = connection.controlTransfer(0x21, 0x66, 0x0000, interfaceId, null, 0, 2000);
            PtpLog.d("deviceReset: controlTransfer(0x21,0x66) iface=" + interfaceId + " ret=" + rc);
        } catch (Exception error) {
            PtpLog.e("deviceReset: controlTransfer threw", error);
        }
        clearHalt(in);
        clearHalt(out);
        sleepQuiet(60);
    }

    /**
     * Full software recovery for a latched Canon pipe.
     *
     * A PTP DeviceReset (0x66) does not clear a data phase the host abandoned:
     * the camera keeps the command pending and NAKs every subsequent bulk OUT.
     * Tearing the configuration down and rebuilding it (SET_CONFIGURATION 0 then
     * the original bConfigurationValue) resets the device's endpoint state without
     * a physical replug, then we re-claim the interface and drain.
     */
    public void recoverPipe(String reason) {
        PtpLog.w("recover: " + reason);
        deviceReset();
        reconfigReset();
        drainStale();
        drainEvents();
    }

    private void reconfigReset() {
        if (connection == null || usbConfig == null) {
            PtpLog.w("reconfigReset: no configuration handle, skipping reconfiguration");
            return;
        }
        int configId = usbConfig.getId();
        try {
            int rc0 = connection.controlTransfer(0x00, 0x09, 0x0000, 0, null, 0, 1000);
            PtpLog.d("reconfigReset: SET_CONFIGURATION 0 ret=" + rc0);
            sleepQuiet(120);
            boolean restored = connection.setConfiguration(usbConfig);
            PtpLog.d("reconfigReset: setConfiguration id=" + configId + " -> " + restored);
            if (!restored && configId > 0) {
                int rc1 = connection.controlTransfer(0x00, 0x09, configId, 0, null, 0, 1000);
                PtpLog.d("reconfigReset: SET_CONFIGURATION " + configId + " ret=" + rc1);
            }
            sleepQuiet(120);
        } catch (Throwable error) {
            PtpLog.e("reconfigReset threw", error);
        }
        // Reconfiguring drops interface claims; re-claim before using the endpoints.
        if (usbInterface != null) {
            try {
                boolean claimed = connection.claimInterface(usbInterface, true);
                PtpLog.d("reconfigReset: re-claim iface id=" + usbInterface.getId() + " -> " + claimed);
            } catch (Throwable error) {
                PtpLog.e("reconfigReset: re-claim threw", error);
            }
        }
        ioReset();
        clearHalt(in);
        clearHalt(out);
        sleepQuiet(60);
    }

    public void drainEvents() {
        if (eventIn == null || connection == null) return;
        byte[] buffer = new byte[64];
        int drained = 0;
        for (int i = 0; i < 32; i++) {
            int read = connection.bulkTransfer(eventIn, buffer, buffer.length, 2);
            if (read <= 0) break;
            drained++;
            PtpLog.d("drainEvents: event bytes=" + read + " hex=" + hex(buffer, read));
        }
        if (drained > 0) PtpLog.d("drainEvents: drained " + drained + " event(s)");
    }

    public void closeSession() {
        if (!session) return;
        try {
            executeAt(OP_CLOSE_SESSION, transaction++);
        } catch (Exception ignored) {
        }
        session = false;
    }

    public List<Integer> storageIds() throws IOException {
        byte[] data = dataIn(OP_GET_STORAGE_IDS);
        List<Integer> ids = parseU32Array(data);
        PtpLog.d("storageIds: count=" + ids.size() + " ids=" + ids + " bytes=" + (data == null ? -1 : data.length)
                + " hex=" + hex(data, 64));
        return ids;
    }

    private List<Integer> handlesFor(int storage, int association) throws IOException {
        PtpLog.d("objectHandles: storage=0x" + Integer.toHexString(storage)
                + " association=0x" + Integer.toHexString(association));
        byte[] data = dataIn(OP_GET_OBJECT_HANDLES, storage, 0, association);
        List<Integer> handles = parseU32Array(data);
        PtpLog.d("objectHandles: association=0x" + Integer.toHexString(association)
                + " count=" + handles.size() + " bytes=" + (data == null ? -1 : data.length)
                + " hex=" + hex(data, 64));
        return handles;
    }

    /**
     * Canon answers GetObjectHandles inconsistently for the "all" vs "root" association
     * depending on camera state (the T7 returned 81 objects one session and 4 the next).
     * Query both and union, so a partial answer never hides the card's photos.
     */
    public List<Integer> objectHandles(int storage) throws IOException {
        java.util.LinkedHashSet<Integer> union = new java.util.LinkedHashSet<>();
        IOException last = null;
        for (int association : new int[]{ALL_OBJECTS, ROOT_OBJECTS}) {
            try {
                union.addAll(handlesFor(storage, association));
            } catch (IOException error) {
                PtpLog.e("objectHandles: association=0x" + Integer.toHexString(association) + " failed", error);
                last = error;
            }
        }
        if (union.isEmpty() && last != null) throw last;
        return new ArrayList<>(union);
    }

    /**
     * If the union is small it is probably folders only, so walk into association
     * objects (format 0x3001) to collect the files they contain.
     */
    private void expandAssociations(int storage, java.util.LinkedHashSet<Integer> handles) {
        java.util.HashSet<Integer> checked = new java.util.HashSet<>();
        for (int pass = 0; pass < 4; pass++) {
            List<Integer> batch = new ArrayList<>();
            for (int handle : handles) if (checked.add(handle)) batch.add(handle);
            if (batch.isEmpty()) break;
            boolean added = false;
            for (int handle : batch) {
                CanonPtp.ObjectInfo info;
                try {
                    info = objectInfo(handle);
                } catch (IOException error) {
                    PtpLog.e("expandAssociations: ObjectInfo handle=" + handle + " failed", error);
                    continue;
                }
                if (info.format != FORMAT_ASSOCIATION) continue;
                try {
                    for (int child : handlesFor(storage, handle)) {
                        if (handles.add(child)) added = true;
                    }
                } catch (IOException error) {
                    PtpLog.e("expandAssociations: children of " + handle + " failed", error);
                }
            }
            if (!added) break;
        }
    }

    public List<Integer> allObjectHandles() throws IOException {
        java.util.LinkedHashSet<Integer> handles = new java.util.LinkedHashSet<>();
        List<Integer> storages = new ArrayList<>();
        try {
            storages = storageIds();
        } catch (IOException error) {
            PtpLog.e("allObjectHandles: GetStorageIDs failed, will try ALL_STORAGE", error);
        }
        if (storages.isEmpty()) storages.add(ALL_STORAGE);
        PtpLog.d("allObjectHandles: storages=" + storages);
        IOException last = null;
        for (int storage : storages) {
            try {
                List<Integer> got = objectHandles(storage);
                PtpLog.d("allObjectHandles: storage=0x" + Integer.toHexString(storage) + " returned " + got.size());
                handles.addAll(got);
                // A small union usually means "folders only" on Canon; recurse into them.
                if (!got.isEmpty() && got.size() <= 24) {
                    PtpLog.d("allObjectHandles: small union, expanding folder associations");
                    expandAssociations(storage, handles);
                }
            } catch (IOException error) {
                PtpLog.e("allObjectHandles: storage=0x" + Integer.toHexString(storage) + " failed", error);
                last = error;
            }
        }
        if (handles.isEmpty()) {
            PtpLog.w("allObjectHandles: empty so far, retrying with ALL_STORAGE");
            try {
                handles.addAll(objectHandles(ALL_STORAGE));
            } catch (IOException error) {
                PtpLog.e("allObjectHandles: ALL_STORAGE fallback failed", error);
                last = error;
            }
        }
        if (handles.isEmpty() && last != null) throw last;
        PtpLog.d("allObjectHandles: total unique handles=" + handles.size());
        return new ArrayList<>(handles);
    }

    public ObjectInfo objectInfo(int handle) throws IOException {
        byte[] data = dataIn(OP_GET_OBJECT_INFO, handle);
        if (data == null) throw new IOException("no ObjectInfo data for handle " + handle);
        if (data.length < 54) throw new IOException("short ObjectInfo for handle " + handle);
        ByteBuffer buffer = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN);
        ObjectInfo info = new ObjectInfo();
        info.handle = handle;
        info.storageId = buffer.getInt(0);
        info.format = buffer.getShort(4) & 0xFFFF;
        info.size = buffer.getInt(8) & 0xFFFFFFFFL;
        info.sequence = buffer.getInt(48);
        int nameLength = data[52] & 0xFF;
        if (nameLength > 1 && 53 + (nameLength - 1) * 2 <= data.length) {
            info.filename = new String(data, 53, (nameLength - 1) * 2, StandardCharsets.UTF_16LE);
        }
        if (info.filename == null || info.filename.isEmpty()) {
            info.filename = "IMG_" + handle + ".jpg";
        }
        PtpLog.d("objectInfo: handle=" + handle + " format=0x" + Integer.toHexString(info.format)
                + " size=" + info.size + " name=" + info.filename + " storage=0x"
                + Integer.toHexString(info.storageId) + " bytes=" + data.length);
        return info;
    }

    public byte[] object(int handle) throws IOException {
        long started = System.currentTimeMillis();
        byte[] data = dataIn(OP_GET_OBJECT, handle);
        if (data == null || data.length == 0) {
            throw new IOException("GetObject returned no data for handle " + handle);
        }
        PtpLog.d("object: handle=" + handle + " bytes=" + data.length
                + " ms=" + (System.currentTimeMillis() - started));
        return data;
    }

    public boolean isJpeg(int format) {
        return format == 0x3801 || format == 0x3800 || format == 0x3802 || format == 0x3803;
    }

    private String parseModel(byte[] data) {
        try {
            if (data == null || data.length < 20) return model;
            int offset = 8;
            offset = skipString(data, offset);
            offset += 2;
            for (int i = 0; i < 5; i++) {
                if (offset + 4 > data.length) return model;
                int count = ByteBuffer.wrap(data, offset, 4).order(ByteOrder.LITTLE_ENDIAN).getInt();
                offset += 4;
                if (count < 0 || count > (data.length - offset) / 2) return model;
                offset += count * 2;
            }
            offset = skipString(data, offset);
            if (offset >= data.length) return model;
            int modelLength = data[offset] & 0xFF;
            offset += 1;
            if (modelLength > 1 && offset + (modelLength - 1) * 2 <= data.length) {
                return new String(data, offset, (modelLength - 1) * 2, StandardCharsets.UTF_16LE);
            }
        } catch (Exception ignored) {
        }
        return model;
    }

    private static int skipString(byte[] data, int offset) {
        if (offset >= data.length) return data.length;
        int length = data[offset] & 0xFF;
        int next = offset + 1 + length * 2;
        return Math.min(next, data.length);
    }

    private byte[] dataIn(int code, int... params) throws IOException {
        IOException last = null;
        for (int attempt = 1; attempt <= 3; attempt++) {
            int tx = transaction++;
            PtpLog.d("dataIn: " + describe(code) + " attempt=" + attempt + " tx=" + tx
                    + " params=" + Arrays.toString(params));
            sendCommand(code, tx, params);
            long started = System.currentTimeMillis();
            try {
                byte[] data = readData(code, tx);
                PtpLog.d("dataIn: " + describe(code) + " tx=" + tx + " ok bytes="
                        + (data == null ? -1 : data.length) + " ms=" + (System.currentTimeMillis() - started));
                return data;
            } catch (PtpStatus status) {
                last = status;
                PtpLog.w("dataIn: " + describe(code) + " tx=" + tx + " status=" + describe(status.code)
                        + " ms=" + (System.currentTimeMillis() - started));
                if (status.code == RC_DEVICE_BUSY || status.code == RC_INCOMPLETE_TRANSFER) {
                    drainStale();
                    sleepQuiet(100L * attempt);
                    continue;
                }
                throw status;
            } catch (IOException error) {
                PtpLog.e("dataIn: " + describe(code) + " tx=" + tx + " failed, resyncing pipe", error);
                drainStale();
                throw error;
            }
        }
        throw last != null ? last : new IOException("PTP operation failed: " + describe(code));
    }

    private int executeAt(int code, int tx, int... params) throws IOException {
        PtpLog.d("executeAt: " + describe(code) + " tx=" + tx + " params=" + Arrays.toString(params));
        sendCommand(code, tx, params);
        long started = System.currentTimeMillis();
        int rc = readStatus(code, tx);
        PtpLog.d("executeAt: " + describe(code) + " tx=" + tx + " -> " + describe(rc)
                + " (" + (System.currentTimeMillis() - started) + "ms)");
        return rc;
    }

    private void sendCommand(int code, int tx, int[] params) throws IOException {
        PtpLog.d("sendCommand: " + describe(code) + " code=0x" + Integer.toHexString(code)
                + " tx=" + tx + " params=" + Arrays.toString(params));
        try {
            writeContainer(1, code, paramsToBytes(params), tx);
        } catch (IOException error) {
            PtpLog.e("sendCommand: write " + describe(code) + " tx=" + tx + " threw", error);
            throw new IOException("write " + describe(code) + " tx " + tx + ": " + error.getMessage());
        }
    }

    private byte[] readData(int code, int tx) throws IOException {
        byte[] data = null;
        for (int guard = 0; guard < 512; guard++) {
            Header header;
            try {
                header = nextHeader();
            } catch (IOException error) {
                throw new IOException("read " + describe(code) + " tx " + tx + ": " + error.getMessage());
            }
            if (header.type == 2) {
                int length = header.length - 12;
                if (length < 0 || length > MAX_OBJECT) {
                    throw new IOException("data too large: " + length + " for " + describe(code));
                }
                if (length > 0) {
                    byte[] payload = new byte[length];
                    readFully(payload);
                    if (header.transaction == tx) data = payload;
                } else if (header.transaction == tx) {
                    data = new byte[0];
                }
                continue;
            }
            if (header.type == 3) {
                PtpLog.d("readData: response " + describe(code) + " tx=" + header.transaction
                        + " code=" + describe(header.code) + " (wanted tx=" + tx + ")");
                if (header.transaction != tx) continue;
                if (header.code != RC_OK) throw new PtpStatus(header.code, code, tx);
                return data;
            }
            throw new IOException("unexpected PTP container " + header.type + " for " + describe(code));
        }
        throw new IOException("too many PTP containers for " + describe(code));
    }

    private int readStatus(int code, int tx) throws IOException {
        for (int guard = 0; guard < 256; guard++) {
            Header header;
            try {
                header = nextHeader();
            } catch (IOException error) {
                throw new IOException("read " + describe(code) + " tx " + tx + ": " + error.getMessage());
            }
            if (header.type == 2) {
                skipPayload(header);
                continue;
            }
            if (header.type == 3) {
                PtpLog.d("readStatus: response " + describe(code) + " tx=" + header.transaction
                        + " code=" + describe(header.code) + " (wanted tx=" + tx + ")");
                if (header.transaction != tx) continue;
                return header.code;
            }
            throw new IOException("unexpected PTP container " + header.type + " for " + describe(code));
        }
        throw new IOException("no PTP response for " + describe(code) + " tx " + tx);
    }

    private Header nextHeader() throws IOException {
        for (int guard = 0; guard < 256; guard++) {
            Header header = readHeader();
            if (header.type != 4) return header;
            PtpLog.d("nextHeader: dropping event code=0x" + Integer.toHexString(header.code)
                    + " tx=" + header.transaction + " len=" + header.length);
        }
        throw new IOException("too many PTP events");
    }

    private void writeContainer(int type, int code, byte[] payload, int tx) throws IOException {
        int length = 12 + (payload == null ? 0 : payload.length);
        ByteBuffer buffer = ByteBuffer.allocate(length).order(ByteOrder.LITTLE_ENDIAN);
        buffer.putInt(length);
        buffer.putShort((short) type);
        buffer.putShort((short) code);
        buffer.putInt(tx);
        if (payload != null) buffer.put(payload);
        byte[] raw = buffer.array();
        PtpLog.d("TX container type=" + type + " code=0x" + Integer.toHexString(code)
                + " tx=" + tx + " len=" + length + " hex=" + hex(raw, 64));
        writeFully(raw);
    }

    private Header readHeader() throws IOException {
        byte[] head = new byte[12];
        readFully(head, 0, 12);
        ByteBuffer buffer = ByteBuffer.wrap(head).order(ByteOrder.LITTLE_ENDIAN);
        Header header = new Header();
        header.length = buffer.getInt();
        header.type = buffer.getShort() & 0xFFFF;
        header.code = buffer.getShort() & 0xFFFF;
        header.transaction = buffer.getInt();
        PtpLog.d("RX header type=" + header.type + " code=0x" + Integer.toHexString(header.code)
                + " tx=" + header.transaction + " len=" + header.length);
        if (header.length < 12) throw new IOException("bad PTP length " + header.length);
        int extra = header.length - 12;
        if (header.type != 2 && extra > 0) {
            PtpLog.d("RX header: skipping " + extra + " payload bytes for non-data container");
            skipBytes(extra);
        }
        return header;
    }

    private void skipPayload(Header header) throws IOException {
        int length = header.length - 12;
        if (length > 0) skipBytes(length);
    }

    private void skipBytes(int length) throws IOException {
        ioSkip(length);
    }

    private void writeFully(byte[] data) throws IOException {
        if (connection == null || out == null) {
            throw new IOException("USB write with no open connection/out endpoint");
        }
        int offset = 0;
        long started = System.currentTimeMillis();
        while (offset < data.length) {
            int chunk = Math.min(USB_CHUNK, data.length - offset);
            int sent = -1;
            for (int attempt = 1; attempt <= WRITE_RETRIES; attempt++) {
                long t0 = System.currentTimeMillis();
                sent = connection.bulkTransfer(out, data, offset, chunk, WRITE_TIMEOUT_MS);
                PtpLog.d("bulk OUT ep=" + ep(out) + " off=" + offset + " len=" + chunk
                        + " attempt=" + attempt + "/" + WRITE_RETRIES + " ret=" + sent
                        + " ms=" + (System.currentTimeMillis() - t0));
                if (sent > 0) break;
                PtpLog.w("bulk OUT returned " + sent + " (stall/timeout), clearing halt on " + ep(out));
                clearHalt(out);
                if (attempt < WRITE_RETRIES) sleepQuiet(60L * attempt);
            }
            if (sent <= 0) {
                PtpLog.e("bulk OUT FAILED ep=" + ep(out) + " off=" + offset + " len=" + chunk
                        + " ret=" + sent + " totalMs=" + (System.currentTimeMillis() - started), null);
                throw new IOException("USB write failed after " + WRITE_RETRIES
                        + " attempts (bulkTransfer=" + sent + ")");
            }
            offset += sent;
        }
        if (data.length > 64) {
            PtpLog.d("bulk OUT complete bytes=" + data.length
                    + " ms=" + (System.currentTimeMillis() - started));
        }
    }

    /**
     * Buffered bulk-IN stream.
     *
     * A bulk IN URB smaller than one max-packet (512) makes the host controller
     * discard the rest of the device's packet, which desyncs the PTP container
     * stream and leaves the camera with a half-delivered transaction. Never issue
     * a short IN URB: always read at least one full max-packet into {@link #ioBuffer}
     * and hand bytes out of it. This is the fix for the "GetDeviceInfo threw, then
     * every bulk OUT timed out" failure.
     */
    private void ioReset() {
        ioPos = 0;
        ioLen = 0;
    }

    private void ioPhysicalRead(int timeoutMs) throws IOException {
        if (connection == null || in == null) {
            throw new IOException("USB read with no open connection/in endpoint");
        }
        int available = ioLen - ioPos;
        if (ioPos > 0) {
            System.arraycopy(ioBuffer, ioPos, ioBuffer, 0, available);
            ioPos = 0;
            ioLen = available;
        }
        int request = Math.min(USB_CHUNK, ioBuffer.length - ioLen);
        if (request < USB_MAX_PACKET) {
            // Cannot happen for header-sized reads; guard against a runaway stream.
            throw new IOException("PTP read buffer exhausted (pending=" + available + ")");
        }
        int read = -1;
        long started = System.currentTimeMillis();
        for (int attempt = 1; attempt <= READ_RETRIES; attempt++) {
            long t0 = System.currentTimeMillis();
            read = connection.bulkTransfer(in, ioBuffer, ioLen, request, timeoutMs);
            PtpLog.d("bulk IN ep=" + ep(in) + " want=" + request + " attempt=" + attempt
                    + "/" + READ_RETRIES + " ret=" + read + " ms=" + (System.currentTimeMillis() - t0));
            if (read > 0) break;
            PtpLog.w("bulk IN returned " + read + " (timeout/stall), clearing halt on " + ep(in));
            clearHalt(in);
            if (attempt < READ_RETRIES) sleepQuiet(60L * attempt);
        }
        if (read <= 0) {
            throw new IOException("USB read timeout after " + READ_RETRIES
                    + " attempts (bulkTransfer=" + read + ", " + (System.currentTimeMillis() - started) + "ms)");
        }
        ioLen += read;
    }

    private void ioRead(byte[] data, int offset, int length) throws IOException {
        int need = length;
        int out = offset;
        while (need > 0) {
            if (ioPos < ioLen) {
                int take = Math.min(need, ioLen - ioPos);
                System.arraycopy(ioBuffer, ioPos, data, out, take);
                ioPos += take;
                out += take;
                need -= take;
            } else {
                ioPhysicalRead(READ_TIMEOUT_MS);
            }
        }
    }

    private void ioSkip(int length) throws IOException {
        int need = length;
        while (need > 0) {
            if (ioPos < ioLen) {
                int take = Math.min(need, ioLen - ioPos);
                ioPos += take;
                need -= take;
            } else {
                ioPhysicalRead(READ_TIMEOUT_MS);
            }
        }
    }

    private void readFully(byte[] data) throws IOException {
        ioRead(data, 0, data.length);
    }

    private void readFully(byte[] data, int offset, int length) throws IOException {
        ioRead(data, offset, length);
    }

    private int drainStale() {
        if (connection == null || in == null) return 0;
        clearHalt(in);
        clearHalt(out);
        ioReset();
        byte[] stale = new byte[Math.max(USB_MAX_PACKET, 4096)];
        int drained = 0;
        for (int i = 0; i < 16; i++) {
            int read;
            try {
                read = connection.bulkTransfer(in, stale, 0, stale.length, 30);
            } catch (Throwable error) {
                PtpLog.e("drainStale: read threw", error);
                break;
            }
            if (read <= 0) break;
            drained += read;
            PtpLog.d("drainStale: dropped " + read + " stale bytes hex=" + hex(stale, Math.min(read, 32)));
        }
        if (drained > 0) PtpLog.d("drainStale: total dropped=" + drained);
        return drained;
    }

    private void clearHalt(UsbEndpoint endpoint) {
        if (connection == null || endpoint == null) return;
        try {
            int rc = connection.controlTransfer(0x02, 0x01, 0x0000, endpoint.getAddress(), null, 0, 500);
            PtpLog.d("clearHalt ep=" + ep(endpoint) + " ret=" + rc);
        } catch (Exception error) {
            PtpLog.e("clearHalt ep=" + ep(endpoint) + " threw", error);
        }
    }

    private static void sleepQuiet(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }

    private static byte[] paramsToBytes(int[] params) {
        if (params == null || params.length == 0) return null;
        ByteBuffer buffer = ByteBuffer.allocate(params.length * 4).order(ByteOrder.LITTLE_ENDIAN);
        for (int value : params) buffer.putInt(value);
        return buffer.array();
    }

    private static String ep(UsbEndpoint endpoint) {
        if (endpoint == null) return "null";
        return "0x" + Integer.toHexString(endpoint.getAddress())
                + "/" + (endpoint.getDirection() == UsbConstants.USB_DIR_IN ? "IN" : "OUT")
                + "/type" + endpoint.getType() + "/mp" + endpoint.getMaxPacketSize();
    }

    private static String hex(byte[] data, int max) {
        if (data == null) return "null";
        int count = Math.min(data.length, Math.max(0, max));
        StringBuilder sb = new StringBuilder(count * 3 + 16);
        for (int i = 0; i < count; i++) {
            if (i > 0) sb.append(' ');
            int value = data[i] & 0xFF;
            if (value < 16) sb.append('0');
            sb.append(Integer.toHexString(value));
        }
        if (data.length > count) sb.append(" ...(").append(data.length).append("B)");
        return sb.toString();
    }

    private static List<Integer> parseU32Array(byte[] data) {
        List<Integer> values = new ArrayList<>();
        if (data == null || data.length < 4) return values;
        ByteBuffer buffer = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN);
        int count = buffer.getInt();
        int available = (data.length - 4) / 4;
        if (count < 0) count = 0;
        if (count > available) count = available;
        for (int i = 0; i < count; i++) values.add(buffer.getInt());
        return values;
    }

    private static String describe(int code) {
        switch (code) {
            case RC_OK: return "OK";
            case RC_GENERAL_ERROR: return "GeneralError";
            case RC_SESSION_NOT_OPEN: return "SessionNotOpen";
            case RC_INVALID_TRANSACTION_ID: return "InvalidTransactionID";
            case RC_OPERATION_NOT_SUPPORTED: return "OperationNotSupported";
            case RC_INCOMPLETE_TRANSFER: return "IncompleteTransfer";
            case RC_INVALID_STORAGE_ID: return "InvalidStorageId";
            case RC_INVALID_OBJECT: return "InvalidObjectHandle";
            case RC_ACCESS_DENIED: return "AccessDenied";
            case RC_DEVICE_BUSY: return "DeviceBusy";
            case RC_SESSION_ALREADY_OPEN: return "SessionAlreadyOpen";
            case OP_GET_DEVICE_INFO: return "GetDeviceInfo";
            case OP_OPEN_SESSION: return "OpenSession";
            case OP_CLOSE_SESSION: return "CloseSession";
            case OP_GET_STORAGE_IDS: return "GetStorageIDs";
            case OP_GET_OBJECT_HANDLES: return "GetObjectHandles";
            case OP_GET_OBJECT_INFO: return "GetObjectInfo";
            case OP_GET_OBJECT: return "GetObject";
            default: return "0x" + Integer.toHexString(code);
        }
    }

    @Override
    public void close() {
        closeInternal(true);
    }

    /** Drops the connection without trying CloseSession on a possibly-stalled pipe. */
    public void abandon() {
        closeInternal(false);
    }

    private void closeInternal(boolean closeSessionFirst) {
        PtpLog.d("close: closeSessionFirst=" + closeSessionFirst + " session=" + session);
        if (closeSessionFirst && session) closeSession();
        if (connection != null) {
            if (usbInterface != null) {
                try {
                    connection.releaseInterface(usbInterface);
                } catch (Exception error) {
                    PtpLog.e("close: releaseInterface threw", error);
                }
            }
            connection.close();
            connection = null;
        }
        usbInterface = null;
        in = null;
        out = null;
        eventIn = null;
        session = false;
        ioReset();
    }

    private static final class Header {
        int length;
        int type;
        int code;
        int transaction;
    }

    private static final class PtpStatus extends IOException {
        final int code;

        PtpStatus(int code, int operation, int tx) {
            super(describe(operation) + " -> PTP " + describe(code) + " (tx " + tx + ")");
            this.code = code;
        }
    }

    public static final class ObjectInfo {
        public int handle;
        public int storageId;
        public int format;
        public long size;
        public int sequence;
        public String filename;

        public boolean isJpeg() {
            return format == 0x3801 || format == 0x3800 || format == 0x3802 || format == 0x3803;
        }
    }
}
