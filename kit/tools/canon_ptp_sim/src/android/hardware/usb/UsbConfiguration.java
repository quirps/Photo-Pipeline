package android.hardware.usb;

public class UsbConfiguration {
    private final int id;

    public UsbConfiguration(int id) {
        this.id = id;
    }

    public int getId() {
        return id;
    }
}
