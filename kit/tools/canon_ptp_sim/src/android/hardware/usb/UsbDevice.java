package android.hardware.usb;

public class UsbDevice {
    private final int vendor;
    private final UsbInterface[] interfaces;

    public UsbDevice(int vendor, UsbInterface[] interfaces) {
        this.vendor = vendor;
        this.interfaces = interfaces;
    }

    public int getVendorId() {
        return vendor;
    }

    public int getProductId() {
        return 0;
    }

    public String getDeviceName() {
        return "sim-canon";
    }

    public int getInterfaceCount() {
        return interfaces.length;
    }

    public UsbInterface getInterface(int index) {
        return interfaces[index];
    }

    public int getConfigurationCount() {
        return 1;
    }

    public UsbConfiguration getConfiguration(int index) {
        return new UsbConfiguration(1);
    }
}
