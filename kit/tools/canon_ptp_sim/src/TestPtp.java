import android.hardware.usb.UsbConstants;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbDeviceConnection;
import android.hardware.usb.UsbEndpoint;
import android.hardware.usb.UsbInterface;
import android.hardware.usb.UsbManager;
import com.photopipeline.relay.CanonPtp;
import test.FakeCanon;

import java.util.List;

public class TestPtp {
    public static void main(String[] args) throws Exception {
        basicFlow();
        transientStallRecovery();
        latchedPipeRecovery();
        staleTransactionRecovery();
        System.out.println("ALL PTP SIMULATOR TESTS PASSED");
    }

    private static void basicFlow() throws Exception {
        FakeCanon canon = new FakeCanon();
        CanonPtp ptp = connect(canon);
        try {
            ptp.openSession();
            assertEquals("Canon EOS 2000D", ptp.model(), "model parsed from DeviceInfo");

            List<Integer> handles = ptp.allObjectHandles();
            assertTrue(handles.contains(10) && handles.contains(11) && handles.contains(12),
                    "all three files returned across ALL + ROOT associations: " + handles);

            int jpegs = 0;
            for (int handle : handles) {
                CanonPtp.ObjectInfo info = ptp.objectInfo(handle);
                if (!info.isJpeg()) continue;
                byte[] data = ptp.object(handle);
                assertEquals(info.size, (long) data.length, "downloaded size for " + info.filename);
                jpegs++;
            }
            assertEquals(2, jpegs, "two JPEGs found");
            assertEquals(0, canon.badTransactionRejects, "no OpenSession rejected for bad tx");
            for (int tx : canon.openSessionTx) {
                assertEquals(0, tx, "OpenSession transaction id must be 0");
            }
            System.out.println("basicFlow ok: " + canon.log.size() + " commands, " + jpegs + " JPEGs");
        } finally {
            ptp.close();
        }
    }

    private static void latchedPipeRecovery() throws Exception {
        FakeCanon canon = new FakeCanon();
        canon.injectLatched();
        CanonPtp ptp = connect(canon);
        try {
            ptp.openSession();
            assertEquals("Canon EOS 2000D", ptp.model(), "session opened after clearing a latched pipe");
            assertTrue(canon.configResets >= 1, "USB reconfiguration was issued");
            assertEquals(0, canon.overruns, "no short bulk IN URB was issued");
            System.out.println("latchedPipeRecovery ok: configResets=" + canon.configResets);
        } finally {
            ptp.close();
        }
    }

    private static void staleTransactionRecovery() throws Exception {
        FakeCanon canon = new FakeCanon();
        canon.injectStaleDataContainer();
        CanonPtp ptp = connect(canon);
        try {
            ptp.openSession();
            assertEquals("Canon EOS 2000D", ptp.model(), "session opened after clearing stale bytes");
            assertTrue(canon.configResets >= 1, "stale bytes triggered a USB reconfiguration");
            assertEquals(0, canon.overruns, "no short bulk IN URB was issued");
            System.out.println("staleTransactionRecovery ok: configResets=" + canon.configResets);
        } finally {
            ptp.close();
        }
    }

    private static void transientStallRecovery() throws Exception {
        FakeCanon canon = new FakeCanon();
        canon.injectOpenSessionFailures(3);
        CanonPtp ptp = connect(canon);
        try {
            ptp.openSession();
            assertEquals("Canon EOS 2000D", ptp.model(), "session recovered after stall");
            assertTrue(canon.deviceResets >= 1, "device reset was issued between attempts");
            assertTrue(canon.openSessionCount >= 2, "OpenSession retried");
            System.out.println("transientStallRecovery ok: openSessionCount="
                    + canon.openSessionCount + " deviceResets=" + canon.deviceResets);
        } finally {
            ptp.close();
        }
    }

    private static CanonPtp connect(FakeCanon canon) {
        UsbEndpoint bulkIn = new UsbEndpoint(0x81, UsbConstants.USB_ENDPOINT_XFER_BULK,
                UsbConstants.USB_DIR_IN, 512);
        UsbEndpoint bulkOut = new UsbEndpoint(0x02, UsbConstants.USB_ENDPOINT_XFER_BULK,
                UsbConstants.USB_DIR_OUT, 512);
        UsbEndpoint eventIn = new UsbEndpoint(0x83, UsbConstants.USB_ENDPOINT_XFER_INT,
                UsbConstants.USB_DIR_IN, 8);
        UsbInterface iface = new UsbInterface(0, UsbConstants.USB_CLASS_STILL_IMAGE, 1, 1,
                new UsbEndpoint[]{bulkIn, bulkOut, eventIn});
        UsbDevice device = new UsbDevice(CanonPtp.CANON_VENDOR, new UsbInterface[]{iface});
        UsbDeviceConnection connection = new UsbDeviceConnection(canon);
        UsbManager manager = new UsbManager(connection);
        CanonPtp ptp = new CanonPtp();
        assertTrue(ptp.open(manager, device), "open camera");
        return ptp;
    }

    private static void assertTrue(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static void assertEquals(Object expected, Object actual, String message) {
        if (expected == null ? actual != null : !expected.equals(actual)) {
            throw new AssertionError(message + " (expected " + expected + ", got " + actual + ")");
        }
    }
}
