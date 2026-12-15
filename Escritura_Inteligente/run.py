import uvicorn
import socket
from zeroconf import ServiceInfo, Zeroconf

if __name__ == '__main__':
    hostname = "escritura.local"
    port = 8765

    zeroconf = Zeroconf()
    ip = socket.gethostbyname(socket.gethostname())

    info = ServiceInfo(
        "_http._tcp.local.",
        "Escritura Inteligente._http._tcp.local.",
        addresses=[socket.inet_aton(ip)],
        port=port,
        properties={},
        server=hostname + "."
    )

    zeroconf.register_service(info)

    try:
        print(f"Sistema disponível em http://{hostname}:{port}/")
        uvicorn.run('app:app', host='0.0.0.0', port=port)
    finally:
        zeroconf.unregister_service(info)
        zeroconf.close()