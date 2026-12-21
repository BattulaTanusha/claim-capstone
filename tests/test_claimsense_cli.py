from claimsense.cli import main

def test_cli_invokes_uvicorn(monkeypatch):
    calls={}
    monkeypatch.setattr("uvicorn.run",lambda *args,**kwargs:calls.update(kwargs))
    monkeypatch.setattr("sys.argv",["claimsense","--host","0.0.0.0","--port","8123"])
    main()
    assert calls["port"]==8123 and calls["host"]=="0.0.0.0"
