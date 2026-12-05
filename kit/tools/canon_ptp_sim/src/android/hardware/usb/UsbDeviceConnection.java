package android.hardware.usb;

import test.FakeCanon;

public class UsbDeviceConnection {
    private final FakeCanon canon;

    public UsbDeviceConnection(FakeCanon canon) {
        this.canon = canon;
    }

    public int bulkTransfer(UsbEndpoint endpoint, byte[] buffer, int length, int timeout) {
        return bulkTransfer(endpoint, buffer, 0, length, timeout);
    }

    public int bulkTransfer(UsbEndpoint endpoint, byte[] buffer, int offset, int length, int timeout) {
        if (endpoint.getDirection() == UsbConstants.USB_DIR_OUT) {
            return canon.write(buffer, offset, length);
        }
        if (endpoint.getAddress() == 0x83) {
            return 0;
        }
        return canon.readIn(buffer, offset, length);
    }

    public int controlTransfer(int requestType, int request, int value, int index,
                               byte[] buffer, int length, int timeout) {
        if (request == 0x66) canon.noteDeviceReset();
        if (request == 0x09) canon.noteSetConfiguration(value);
        return 0;
    }

    public boolean setConfiguration(UsbConfiguration configuration) {
        canon.noteSetConfiguration(configuration == null ? 0 : configuration.getId());
        return true;
    }

    public boolean claimInterface(UsbInterface iface, boolean force) {
        return true;
    }

    public boolean releaseInterface(UsbInterface iface) {
        return true;
    }

    public void close() {
    }
}
