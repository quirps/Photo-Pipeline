package android.hardware.usb;

public class UsbManager {
    private final UsbDeviceConnection connection;

    public UsbManager(UsbDeviceConnection connection) {
        this.connection = connection;
    }

    public UsbDeviceConnection openDevice(UsbDevice device) {
        return connection;
    }
}
