import datetime
from flask import Flask, request, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///stockflow.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# --- MODELS ---

class Company(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)

class Warehouse(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'))

class Supplier(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100))
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'))

class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sku = db.Column(db.String(50), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    price = db.Column(db.Float, nullable=False)
    low_stock_threshold = db.Column(db.Integer, default=10)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'))
    supplier_id = db.Column(db.Integer, db.ForeignKey('supplier.id'), nullable=True)

class Inventory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'))
    warehouse_id = db.Column(db.Integer, db.ForeignKey('warehouse.id'))
    quantity = db.Column(db.Integer, default=0)
    __table_args__ = (db.UniqueConstraint('product_id', 'warehouse_id', name='_prod_wh_uc'),)

# [NEW] Part 2 Feature: Audit Trail
class InventoryLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    inventory_id = db.Column(db.Integer, db.ForeignKey('inventory.id'))
    change_amount = db.Column(db.Integer, nullable=False)  # e.g., +50 or -5
    reason = db.Column(db.String(50), nullable=False)      # 'initial_stock', 'sale', 'restock'
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

class Sale(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'))
    quantity = db.Column(db.Integer)
    sold_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

# --- ROUTES ---

@app.route('/api/products', methods=['POST'])
def create_product():
    data = request.json
    required = ['name', 'sku', 'price', 'warehouse_id', 'initial_quantity', 'company_id']
    if not all(k in data for k in required):
        return jsonify({"error": "Missing fields"}), 400

    try:
        # 1. Create Product
        new_product = Product(
            name=data['name'],
            sku=data['sku'],
            price=float(data['price']),
            company_id=data['company_id'],
            low_stock_threshold=data.get('threshold', 10)
        )
        db.session.add(new_product)
        db.session.flush()

        # 2. Create Inventory
        qty = int(data['initial_quantity'])
        new_inventory = Inventory(
            product_id=new_product.id,
            warehouse_id=data['warehouse_id'],
            quantity=qty
        )
        db.session.add(new_inventory)
        db.session.flush() # Need the ID for the log

        # [NEW] 3. Create Audit Log
        log = InventoryLog(
            inventory_id=new_inventory.id,
            change_amount=qty,
            reason="initial_stock"
        )
        db.session.add(log)
        
        # 4. Atomic Commit
        db.session.commit()
        
        return jsonify({"message": "Product created", "product_id": new_product.id}), 201

    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "SKU already exists"}), 409
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500

@app.route('/api/companies/<int:company_id>/alerts/low-stock', methods=['GET'])
def get_alerts(company_id):
    thirty_days_ago = datetime.datetime.utcnow() - datetime.timedelta(days=30)
    
    active_products = db.session.query(Sale.product_id)\
        .join(Product).filter(Product.company_id == company_id)\
        .filter(Sale.sold_at >= thirty_days_ago).distinct().all()
    
    active_ids = [r[0] for r in active_products]

    if not active_ids:
        return jsonify({"alerts": [], "note": "No active products found"})

    low_stock = db.session.query(Inventory, Product, Warehouse, Supplier)\
        .join(Product, Inventory.product_id == Product.id)\
        .join(Warehouse, Inventory.warehouse_id == Warehouse.id)\
        .outerjoin(Supplier, Product.supplier_id == Supplier.id)\
        .filter(Product.id.in_(active_ids))\
        .filter(Inventory.quantity <= Product.low_stock_threshold).all()

    alerts = []
    for inv, prod, wh, sup in low_stock:
        total_sales = db.session.query(func.sum(Sale.quantity))\
            .filter(Sale.product_id == prod.id)\
            .filter(Sale.sold_at >= thirty_days_ago).scalar() or 0
        
        daily_velocity = total_sales / 30.0
        days_left = int(inv.quantity / daily_velocity) if daily_velocity > 0 else 999

        alerts.append({
            "product": prod.name,
            "current_stock": inv.quantity,
            "days_until_stockout": days_left,
            "supplier": sup.name if sup else "None"
        })

    return jsonify({"alerts": alerts})

# [NEW] Endpoint to view logs (for debugging)
@app.route('/api/inventory/logs', methods=['GET'])
def get_logs():
    logs = db.session.query(InventoryLog, Product.name, Warehouse.name)\
        .join(Inventory, InventoryLog.inventory_id == Inventory.id)\
        .join(Product, Inventory.product_id == Product.id)\
        .join(Warehouse, Inventory.warehouse_id == Warehouse.id)\
        .all()
        
    result = []
    for log, p_name, w_name in logs:
        result.append({
            "product": p_name,
            "warehouse": w_name,
            "change": log.change_amount,
            "reason": log.reason,
            "time": log.created_at
        })
    return jsonify(result)

# --- UTILITIES ---

@app.cli.command("init-db")
def init_db():
    db.create_all()
    print("Database tables created.")

@app.cli.command("seed-db")
def seed_db():
    comp = Company(name="TechCorp")
    db.session.add(comp)
    db.session.commit()
    wh = Warehouse(name="Main Warehouse", company_id=comp.id)
    sup = Supplier(name="Global Chips Inc", company_id=comp.id, email="sales@chips.com")
    db.session.add_all([wh, sup])
    db.session.commit()
    prod = Product(sku="WID-001", name="Gaming Mouse", price=50.0, 
                   company_id=comp.id, supplier_id=sup.id, low_stock_threshold=20)
    db.session.add(prod)
    db.session.commit()
    inv = Inventory(product_id=prod.id, warehouse_id=wh.id, quantity=5)
    db.session.add(inv)
    # [NEW] Backfill log for seeded data
    log = InventoryLog(inventory_id=inv.id, change_amount=5, reason="initial_stock")
    db.session.add(log)
    for _ in range(3):
        sale = Sale(product_id=prod.id, quantity=10, 
                    sold_at=datetime.datetime.utcnow() - datetime.timedelta(days=5))
        db.session.add(sale)
    db.session.commit()
    print("Database seeded.")

if __name__ == '__main__':
    app.run(debug=True)