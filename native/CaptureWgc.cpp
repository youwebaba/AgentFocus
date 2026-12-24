#include <windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <iostream>
#include <fstream>
#include <thread>
#include <chrono>
#include <filesystem>
#include <vector>
#include <memory>
using namespace winrt;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
using namespace winrt::Windows::Graphics::DirectX::Direct3D11;

static HWND requireBackground(HWND target, DWORD pid) {
  for (int attempt = 0; attempt < 7; ++attempt) {
    const auto foreground = GetForegroundWindow();
    DWORD owner = 0;
    if (foreground && GetWindowThreadProcessId(foreground, &owner)) {
      auto current = foreground;
      for (int depth = 0; current && depth < 32; ++depth) {
        GetWindowThreadProcessId(current, &owner);
        if (owner == pid || current == target || GetAncestor(current, GA_ROOTOWNER) == target)
          throw std::runtime_error("Target is foreground");
        current = GetWindow(current, GW_OWNER);
      }
      if (!current) return foreground;
      break;
    }
    if (attempt < 6) std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  throw std::runtime_error("Foreground window ownership unavailable");
}

int wmain(int argc,wchar_t** argv){
 try{
  if (argc != 6) throw std::runtime_error("usage: CaptureWgc HWND PID output.bmp created guard");
  const auto hwnd = reinterpret_cast<HWND>(static_cast<uintptr_t>(std::stoull(argv[1])));
  const auto pid = std::stoul(argv[2]);
  const auto created = std::stoull(argv[4]);
  winrt::handle guard{OpenEventW(SYNCHRONIZE, FALSE, argv[5])};
  winrt::handle process{OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, FALSE, pid)};
  auto checkTarget = [&] {
    if (!guard || WaitForSingleObject(guard.get(), 0) != WAIT_TIMEOUT)
      throw std::runtime_error("Permission revoked");
    DWORD owner = 0;
    if (!process || WaitForSingleObject(process.get(), 0) != WAIT_TIMEOUT ||
        GetAncestor(hwnd, GA_ROOT) != hwnd || !GetWindowThreadProcessId(hwnd, &owner) || owner != pid)
      throw std::runtime_error("Window identity changed");
    FILETIME start{}, end{}, kernel{}, user{};
    if (!GetProcessTimes(process.get(), &start, &end, &kernel, &user) ||
        ((static_cast<unsigned long long>(start.dwHighDateTime) << 32) | start.dwLowDateTime) != created)
      throw std::runtime_error("Process identity changed");
    if (!IsWindowVisible(hwnd) || IsIconic(hwnd))
      throw std::runtime_error("Window must be visible and restored");
  };
  checkTarget();
  const auto foreground=requireBackground(hwnd, pid);
  bool focusUnchanged = true;
  init_apartment(apartment_type::multi_threaded);
  if(!GraphicsCaptureSession::IsSupported()) throw std::runtime_error("WGC unavailable");
  auto factory=get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
  GraphicsCaptureItem item{nullptr};
  check_hresult(factory->CreateForWindow(hwnd,guid_of<GraphicsCaptureItem>(),put_abi(item)));
  auto size=item.Size();
  if(size.Width<=0||size.Height<=0||((long long)size.Width)*size.Height>16000000)throw std::runtime_error("Unsupported bounds");
  com_ptr<ID3D11Device> dev; com_ptr<ID3D11DeviceContext> ctx;
  check_hresult(D3D11CreateDevice(nullptr,D3D_DRIVER_TYPE_HARDWARE,nullptr,D3D11_CREATE_DEVICE_BGRA_SUPPORT,nullptr,0,D3D11_SDK_VERSION,dev.put(),nullptr,ctx.put()));
  auto dxgi=dev.as<IDXGIDevice>(); com_ptr<IInspectable> inspectable;
  check_hresult(CreateDirect3D11DeviceFromDXGIDevice(dxgi.get(),inspectable.put()));
  auto device=inspectable.as<IDirect3DDevice>();
  auto pool=Direct3D11CaptureFramePool::CreateFreeThreaded(device,DirectXPixelFormat::B8G8R8A8UIntNormalized,2,size);
  auto session=pool.CreateCaptureSession(item);
  session.IsCursorCaptureEnabled(false);
  focusUnchanged &= requireBackground(hwnd, pid) == foreground;
  checkTarget();
  session.StartCapture();
  Direct3D11CaptureFrame frame{nullptr};
  for (int n = 0; n < 100 && !frame; ++n) {
    if (WaitForSingleObject(guard.get(), 50) != WAIT_TIMEOUT)
      throw std::runtime_error("Permission revoked");
    frame = pool.TryGetNextFrame();
  }
  if(!frame)throw std::runtime_error("No WGC frame arrived");
  auto frameSize=frame.ContentSize();
  if(frameSize.Width!=size.Width||frameSize.Height!=size.Height)throw std::runtime_error("Window resized");
  auto access=frame.Surface().as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>();
  com_ptr<ID3D11Texture2D> texture;check_hresult(access->GetInterface(__uuidof(ID3D11Texture2D),texture.put_void()));
  D3D11_TEXTURE2D_DESC desc{};texture->GetDesc(&desc);
  if(desc.Width<(UINT)size.Width||desc.Height<(UINT)size.Height)throw std::runtime_error("Texture size mismatch");
  desc.Usage=D3D11_USAGE_STAGING;desc.BindFlags=0;desc.CPUAccessFlags=D3D11_CPU_ACCESS_READ;desc.MiscFlags=0;
  com_ptr<ID3D11Texture2D> staging;
  check_hresult(dev->CreateTexture2D(&desc,nullptr,staging.put()));ctx->CopyResource(staging.get(),texture.get());
  D3D11_MAPPED_SUBRESOURCE mapped{};check_hresult(ctx->Map(staging.get(),0,D3D11_MAP_READ,0,&mapped));
  std::vector<char> pixels((size_t)size.Width*size.Height*4);
  for(int y=0;y<size.Height;y++){memcpy(pixels.data()+(size_t)y*size.Width*4,(char*)mapped.pData+(size_t)y*mapped.RowPitch,(size_t)size.Width*4);}
  ctx->Unmap(staging.get(),0);frame.Close();session.Close();pool.Close();
  focusUnchanged &= requireBackground(hwnd, pid) == foreground;
  checkTarget();
  BITMAPFILEHEADER header{};BITMAPINFOHEADER info{};
  info.biSize=sizeof(info);info.biWidth=size.Width;info.biHeight=-size.Height;info.biPlanes=1;info.biBitCount=32;info.biCompression=BI_RGB;info.biSizeImage=(DWORD)pixels.size();
  header.bfType=0x4d42;header.bfOffBits=sizeof(header)+sizeof(info);header.bfSize=header.bfOffBits+info.biSizeImage;
  std::ofstream out(std::filesystem::path(argv[3]),std::ios::binary);
  out.write((char*)&header,sizeof(header));out.write((char*)&info,sizeof(info));out.write(pixels.data(),pixels.size());
  if(!out)throw std::runtime_error("Could not write output");
  focusUnchanged &= requireBackground(hwnd, pid) == foreground;
  checkTarget();
  std::cout<<size.Width<<"x"<<size.Height<<" foreground_unchanged="<<(focusUnchanged?"true":"false")<<"\n";return 0;
 }catch(hresult_error const& e){std::wcerr<<e.message().c_str()<<L" (HRESULT "<<std::hex<<(unsigned)e.code().value<<L")\n";}
 catch(std::exception const& e){std::cerr<<e.what()<<"\n";}
 return 1;
}
