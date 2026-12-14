from config_web import app, run

app.config["LOCAL_AUTO_LOGIN"] = False

if __name__ == "__main__":
    run()
