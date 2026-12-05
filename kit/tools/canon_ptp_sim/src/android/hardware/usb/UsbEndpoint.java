package android.hardware.usb;

public class UsbEndpoint {
    private final int address;
    private final int type;
    private final int direction;
    private final int maxPacket;

    public UsbEndpoint(int address, int type, int direction, int maxPacket) {
        this.address = address;
        this.type = type;
        this.direction = direction;
        this.maxPacket = maxPacket;
    }

    public int getAddress() {
        return address;
    }

    public int getType() {
        return type;
    }

    public int getDirection() {
        return direction;
    }

    public int getMaxPacketSize() {
        return maxPacket;
    }
}
