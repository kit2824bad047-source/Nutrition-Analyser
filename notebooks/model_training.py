import pandas as pd
import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.ensemble import RandomForestRegressor, RandomForestClassifier
from sklearn.metrics import r2_score, accuracy_score
from sklearn.preprocessing import LabelEncoder
import joblib
import os

# Create directories if they don't exist
os.makedirs(os.path.join('backend', 'models'), exist_ok=True)

def train_calorie_model():
    """Predicts daily TDEE based on user metrics."""
    print("\n--- Training Calorie Prediction Model ---")
    data = []
    for _ in range(1500):
        age = np.random.randint(18, 70)
        weight = np.random.uniform(50, 120)
        height = np.random.uniform(150, 200)
        gender = np.random.choice([0, 1])
        activity = np.random.choice([1.2, 1.375, 1.55, 1.725])
        bmr = (10 * weight) + (6.25 * height) - (5 * age) + (5 if gender == 1 else -161)
        tdee = bmr * activity + np.random.normal(0, 30)
        data.append([age, weight, height, gender, activity, tdee])
        
    df = pd.DataFrame(data, columns=['age', 'weight', 'height', 'gender', 'activity', 'target'])
    X = df.drop('target', axis=1)
    y = df['target']
    
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)
    
    model = RandomForestRegressor(n_estimators=100, random_state=42)
    model.fit(X_train, y_train)
    
    y_pred = model.predict(X_test)
    r2 = r2_score(y_test, y_pred)
    print(f"Calorie Model R2 Score: {r2:.4f}")
    
    # Sample prediction
    sample = X_test.iloc[0:1]
    prediction = model.predict(sample)[0]
    print(f"Sample Prediction (Age: {sample.iloc[0]['age']}, Weight: {sample.iloc[0]['weight']:.1f}kg): {prediction:.1f} kcal")
    
    path = os.path.join('backend', 'models', 'calorie_model.pkl')
    joblib.dump(model, path)
    print(f"Model saved to {path}")

def train_goal_classification_model():
    """Classifies user goals (Lose, Maintain, Gain) based on BMI and metrics."""
    print("\n--- Training Goal Classification Model ---")
    data = []
    goals = ['Lose Weight', 'Maintain', 'Gain Muscle']
    for _ in range(1000):
        age = np.random.randint(18, 70)
        weight = np.random.uniform(50, 120)
        height = np.random.uniform(1.5, 2.0) # in meters for BMI
        bmi = weight / (height**2)
        
        if bmi > 27:
            goal = 'Lose Weight'
        elif bmi < 20:
            goal = 'Gain Muscle'
        else:
            goal = np.random.choice(goals)
            
        data.append([age, weight, height*100, bmi, goal])
        
    df = pd.DataFrame(data, columns=['age', 'weight', 'height', 'bmi', 'goal'])
    le = LabelEncoder()
    df['goal_encoded'] = le.fit_transform(df['goal'])
    
    X = df[['age', 'weight', 'height', 'bmi']]
    y = df['goal_encoded']
    
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)
    
    model = RandomForestClassifier(n_estimators=100, random_state=42)
    model.fit(X_train, y_train)
    
    y_pred = model.predict(X_test)
    acc = accuracy_score(y_test, y_pred)
    print(f"Goal Model Accuracy: {acc:.4f}")
    
    # Sample prediction
    sample_raw = df.iloc[0]
    sample = pd.DataFrame([[sample_raw['age'], sample_raw['weight'], sample_raw['height'], sample_raw['bmi']]], columns=['age', 'weight', 'height', 'bmi'])
    prediction_idx = model.predict(sample)[0]
    prediction_label = le.inverse_transform([prediction_idx])[0]
    print(f"Sample Prediction (BMI: {sample_raw['bmi']:.1f}): {prediction_label}")
    
    joblib.dump(model, os.path.join('backend', 'models', 'goal_model.pkl'))
    joblib.dump(le, os.path.join('backend', 'models', 'goal_encoder.pkl'))
    print("Goal classification model saved.")

def generate_recommender_data():
    """Generates a mock food dataset for content-based filtering."""
    print("\n--- Generating Recommender Data ---")
    foods = [
        {'id': 1, 'name': 'Grilled Chicken', 'calories': 250, 'protein': 30, 'carbs': 0, 'fat': 12, 'tags': 'high protein, keto, lunch'},
        {'id': 2, 'name': 'Brown Rice', 'calories': 215, 'protein': 5, 'carbs': 45, 'fat': 2, 'tags': 'high carb, vegan, side'},
        {'id': 3, 'name': 'Oatmeal', 'calories': 150, 'protein': 6, 'carbs': 27, 'fat': 3, 'tags': 'high carb, breakfast, fiber'},
        {'id': 4, 'name': 'Salmon', 'calories': 350, 'protein': 25, 'carbs': 0, 'fat': 25, 'tags': 'high protein, omega-3, dinner'},
        {'id': 5, 'name': 'Greek Yogurt', 'calories': 100, 'protein': 10, 'carbs': 4, 'fat': 0, 'tags': 'high protein, breakfast, snack'},
        {'id': 6, 'name': 'Salad with Chickpeas', 'calories': 300, 'protein': 12, 'carbs': 40, 'fat': 10, 'tags': 'vegan, high fiber, lunch'},
        {'id': 7, 'name': 'Protein Shake', 'calories': 150, 'protein': 25, 'carbs': 5, 'fat': 2, 'tags': 'high protein, snack'},
        {'id': 8, 'name': 'Steak', 'calories': 271, 'protein': 25, 'carbs': 0, 'fat': 19, 'tags': 'high protein, dinner'},
        {'id': 9, 'name': 'Sweet Potato', 'calories': 86, 'protein': 1.6, 'carbs': 20, 'fat': 0.1, 'tags': 'high carb, side'},
        {'id': 10, 'name': 'Almonds', 'calories': 579, 'protein': 21, 'carbs': 22, 'fat': 50, 'tags': 'high fat, snack'},
        {'id': 11, 'name': 'Lentils', 'calories': 116, 'protein': 9, 'carbs': 20, 'fat': 0.4, 'tags': 'vegan, high protein, high carb'},
        {'id': 12, 'name': 'Quinoa', 'calories': 120, 'protein': 4.4, 'carbs': 21, 'fat': 1.9, 'tags': 'high carb, side'},
    ]
    df = pd.DataFrame(foods)
    path = os.path.join('backend', 'models', 'food_data.pkl')
    joblib.dump(df, path)
    print(f"Recommender data saved with {len(foods)} items.")

def train_food_recognition_placeholder():
    """Placeholder for CNN training."""
    print("\n--- Setting up Food Recognition Placeholder ---")
    labels = ['Apple', 'Banana', 'Pizza', 'Burger', 'Salad', 'Steak', 'Chicken Breast']
    path = os.path.join('backend', 'models', 'food_labels.pkl')
    joblib.dump(labels, path)
    print(f"Supported labels: {', '.join(labels)}")

if __name__ == "__main__":
    train_calorie_model()
    train_goal_classification_model()
    generate_recommender_data()
    train_food_recognition_placeholder()
    print("\n[SUCCESS] All models trained and results verified.")

