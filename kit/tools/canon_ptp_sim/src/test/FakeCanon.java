package test;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

public class FakeCanon {
    static final int RC_OK = 0x2001;
    static final int RC_SESSION_NOT_OPEN = 0x2003;
    static final int RC_SESSION_ALREADY_OPEN = 0x201E;
    static final int RC_INVALID_OBJECT = 0x2009;
    static final int RC_NOT_SUPPORTED = 0x2005;

    public final List<String> log = new ArrayList<>();
    public final List<Integer> openSessionTx = new ArrayList<>();
    public int openSessionCount = 0;
    public int badTransactionRejects = 0;
    public int injectedIoFailures = 0;
    public int deviceResets = 0;
    public int configResets = 0;
    public int overruns = 0;

    // Real Canon behavior: once the host abandons a transaction mid data phase
    // (a short IN URB drops the rest of the packet), the camera latches and
    // NAKs every new OUT write. Only a USB reconfiguration clears it; a PTP
    // DeviceReset (0x66) does not.
    private boolean latched = false;

    private boolean sessionOpen = false;
    private final ByteArrayOutputStream input = new ByteArrayOutputStream();
    private final Map<Integer, byte[]> data = new LinkedHashMap<>();
    private final Map<Integer, Info> infos = new LinkedHashMap<>();

    public FakeCanon() {
        data.put(10, bytes(1000, 0x11));
        data.put(11, bytes(1200, 0x22));
        data.put(12, bytes(200, 0x33));
        infos.put(1, new Info(0x3001, 0, 0, "100CANON"));
        infos.put(10, new Info(0x3801, 1000, 100, "IMG_0001.JPG"));
        infos.put(11, new Info(0x3801, 1200, 110, "IMG_0002.JPG"));
        infos.put(12, new Info(0xB103, 200, 120, "IMG_0003.CR2"));
    }

    public synchronized int write(byte[] buffer, int offset, int length) {
        if (latched) {
            log.add("REJECT write while pipe latched");
            return -1;
        }
        if (length < 12) return -1;
        ByteBuffer b = ByteBuffer.wrap(buffer, offset, length).order(ByteOrder.LITTLE_ENDIAN);
        int containerLength = b.getInt();
        int type = b.getShort() & 0xFFFF;
        int code = b.getShort() & 0xFFFF;
        int tx = b.getInt();
        int[] params = new int[(length - 12) / 4];
        for (int i = 0; i < params.length; i++) params[i] = b.getInt();
        log.add(String.format("op=0x%04X tx=%d type=%d len=%d", code, tx, type, containerLength));
        if (type != 1 || containerLength != length) {
            log.add("malformed command container");
            return -1;
        }

        if (code == 0x1002) {
            openSessionCount++;
            openSessionTx.add(tx);
            if (tx != 0) {
                badTransactionRejects++;
                log.add("REJECT OpenSession with tx " + tx + " (USB stall)");
                return -1;
            }
            if (injectedIoFailures > 0) {
                injectedIoFailures--;
                log.add("INJECT OpenSession USB I/O failure");
                return -1;
            }
            if (sessionOpen) {
                response(code, tx, RC_SESSION_ALREADY_OPEN);
            } else {
                sessionOpen = true;
                response(code, tx, RC_OK);
            }
            return length;
        }

        if (!sessionOpen) {
            response(code, tx, RC_SESSION_NOT_OPEN);
            return length;
        }

        switch (code) {
            case 0x1001:
                data(code, tx, deviceInfo());
                response(code, tx, RC_OK);
                break;
            case 0x1004:
                data(code, tx, u32Array(new int[]{0x00010001}));
                response(code, tx, RC_OK);
                break;
            case 0x1007: {
                int association = params.length >= 3 ? params[2] : 0;
                if (association == 0xFFFFFFFF) {
                    data(code, tx, u32Array(new int[]{10, 11, 12}));
                    log.add("GetObjectHandles ALL -> files");
                } else if (association == 0x00000000) {
                    data(code, tx, u32Array(new int[]{1}));
                    log.add("GetObjectHandles ROOT -> folder only");
                } else {
                    data(code, tx, u32Array(new int[]{10, 11, 12}));
                }
                response(code, tx, RC_OK);
                break;
            }
            case 0x1008: {
                Info info = infos.get(params[0]);
                if (info == null) {
                    response(code, tx, RC_INVALID_OBJECT);
                } else {
                    data(code, tx, objectInfo(info));
                    response(code, tx, RC_OK);
                }
                break;
            }
            case 0x1009: {
                byte[] object = data.get(params[0]);
                if (object == null) {
                    response(code, tx, RC_INVALID_OBJECT);
                } else {
                    data(code, tx, object);
                    response(code, tx, RC_OK);
                }
                break;
            }
            case 0x1003:
                sessionOpen = false;
                response(code, tx, RC_OK);
                break;
            default:
                response(code, tx, RC_NOT_SUPPORTED);
                break;
        }
        return length;
    }

    public synchronized int readIn(byte[] buffer, int offset, int length) {
        if (input.size() == 0) return 0;
        byte[] queued = input.toByteArray();
        int packet = Math.min(512, queued.length);
        if (length < packet) {
            // Host URB smaller than the pending packet: the controller drops the
            // whole packet and the transfer fails, exactly like a real bulk IN.
            overruns++;
            latched = true;
            input.reset();
            input.write(queued, packet, queued.length - packet);
            log.add("OVERRUN short IN len=" + length + " dropped=" + packet);
            return -1;
        }
        int count = Math.min(Math.min(length, queued.length), 512);
        System.arraycopy(queued, 0, buffer, offset, count);
        input.reset();
        input.write(queued, count, queued.length - count);
        return count;
    }

    public void injectOpenSessionFailures(int count) {
        injectedIoFailures = count;
    }

    public void injectLatched() {
        latched = true;
    }

    /** Leaves a complete data container unread (as a killed process would) and latches. */
    public void injectStaleDataContainer() {
        data(0x1001, 1, deviceInfo());
        latched = true;
    }

    public void noteDeviceReset() {
        deviceResets++;
    }

    public void noteSetConfiguration(int id) {
        if (id != 0) {
            configResets++;
            latched = false;
            sessionOpen = false;
            log.add("SET_CONFIGURATION " + id + " cleared pipe");
        }
    }

    private void data(int code, int tx, byte[] payload) {
        ByteBuffer b = ByteBuffer.allocate(12 + payload.length).order(ByteOrder.LITTLE_ENDIAN);
        b.putInt(12 + payload.length);
        b.putShort((short) 2);
        b.putShort((short) code);
        b.putInt(tx);
        b.put(payload);
        input.write(b.array(), 0, b.array().length);
    }

    private void response(int code, int tx, int rc) {
        ByteBuffer b = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN);
        b.putInt(12);
        b.putShort((short) 3);
        b.putShort((short) rc);
        b.putInt(tx);
        input.write(b.array(), 0, b.array().length);
    }

    private static byte[] deviceInfo() {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        u16(out, 100);
        u32(out, 0x0000000B);
        u16(out, 100);
        string(out, "Canon EOS");
        u16(out, 0);
        u16Array(out, new int[0]);
        u16Array(out, new int[0]);
        u16Array(out, new int[0]);
        u16Array(out, new int[0]);
        u16Array(out, new int[]{0x3801, 0x3800});
        string(out, "Canon Inc.");
        string(out, "Canon EOS 2000D");
        string(out, "1.0.0");
        string(out, "");
        return out.toByteArray();
    }

    private static byte[] objectInfo(Info info) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        u32(out, 0x00010001);
        u16(out, info.format);
        u16(out, 0);
        u32(out, info.dataSize);
        u16(out, 0x3801);
        u32(out, 0);
        u32(out, 0);
        u32(out, 0);
        u32(out, 6000);
        u32(out, 4000);
        u32(out, 24);
        u32(out, 0);
        u16(out, 0);
        u32(out, 0);
        u32(out, info.sequence);
        string(out, info.name);
        string(out, "20260101T000000");
        string(out, "20260101T000000");
        string(out, "");
        return out.toByteArray();
    }

    private static byte[] u32Array(int[] values) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        u32(out, values.length);
        for (int value : values) u32(out, value);
        return out.toByteArray();
    }

    private static void u16Array(ByteArrayOutputStream out, int[] values) {
        u32(out, values.length);
        for (int value : values) u16(out, value);
    }

    private static void string(ByteArrayOutputStream out, String value) {
        byte[] utf16 = value.getBytes(StandardCharsets.UTF_16LE);
        out.write(value.length() + 1);
        out.write(utf16, 0, utf16.length);
        out.write(0);
        out.write(0);
    }

    private static void u16(ByteArrayOutputStream out, int value) {
        out.write(value & 0xFF);
        out.write((value >> 8) & 0xFF);
    }

    private static void u32(ByteArrayOutputStream out, int value) {
        out.write(value & 0xFF);
        out.write((value >> 8) & 0xFF);
        out.write((value >> 16) & 0xFF);
        out.write((value >> 24) & 0xFF);
    }

    private static byte[] bytes(int count, int seed) {
        byte[] out = new byte[count];
        for (int i = 0; i < count; i++) out[i] = (byte) (seed + i);
        return out;
    }

    private static final class Info {
        final int format;
        final int dataSize;
        final int sequence;
        final String name;

        Info(int format, int dataSize, int sequence, String name) {
            this.format = format;
            this.dataSize = dataSize;
            this.sequence = sequence;
            this.name = name;
        }
    }
}
