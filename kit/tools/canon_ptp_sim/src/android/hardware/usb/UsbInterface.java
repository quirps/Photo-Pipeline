package android.hardware.usb;

public class UsbInterface {
    private final int id;
    private final int cls;
    private final int sub;
    private final int proto;
    private final UsbEndpoint[] endpoints;

    public UsbInterface(int id, int cls, int sub, int proto, UsbEndpoint[] endpoints) {
        this.id = id;
        this.cls = cls;
        this.sub = sub;
        this.proto = proto;
        this.endpoints = endpoints;
    }

    public int getId() {
        return id;
    }

    public int getInterfaceClass() {
        return cls;
    }

    public int getInterfaceSubclass() {
        return sub;
    }

    public int getInterfaceProtocol() {
        return proto;
    }

    public int getEndpointCount() {
        return endpoints.length;
    }

    public UsbEndpoint getEndpoint(int index) {
        return endpoints[index];
    }
}
